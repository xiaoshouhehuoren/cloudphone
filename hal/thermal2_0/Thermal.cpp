/*
 * Realistic MediaTek / Redmi K50 Series Thermal HAL 2.0
 *
 * Replaces AOSP thermal@2.0-service.mock which hardcoded:
 *   - "test temperature sensor" (30.8 C)
 *   - "test cooling device" (FAN 100)
 *   - "cpu_name" (0/0)
 *
 * Reads live battery temperature from /sys/class/power_supply/battery/temp
 * (tenths of C, driven by g98-battery-sim) and live SoC/board thermal_zone
 * temperatures from /sys/class/thermal/thermal_zone*, plus real per-CPU
 * stats from /proc/stat and cooling state from cpufreq scaling_max_freq.
 */

#define LOG_TAG "android.hardware.thermal@2.0-service.mtk"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include <android-base/logging.h>
#include <hidl/HidlTransportSupport.h>

#include "Thermal.h"

namespace android {
namespace hardware {
namespace thermal {
namespace V2_0 {
namespace implementation {

using ::android::sp;
using ::android::hardware::interfacesEqual;
using ::android::hardware::thermal::V1_0::ThermalStatus;
using ::android::hardware::thermal::V1_0::ThermalStatusCode;

namespace {

static bool readTrimmedFile(const std::string& path, std::string* out) {
    std::ifstream ifs(path);
    if (!ifs.is_open()) return false;
    std::string line;
    if (!std::getline(ifs, line)) return false;
    while (!line.empty() && (line.back() == '\r' || line.back() == '\n' ||
                             line.back() == ' ' || line.back() == '\t')) {
        line.pop_back();
    }
    *out = line;
    return !out->empty();
}

static bool readLongFile(const std::string& path, long long* out) {
    std::string s;
    if (!readTrimmedFile(path, &s)) return false;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (end == s.c_str()) return false;
    *out = v;
    return true;
}

static float clampf(float v, float lo, float hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

// Read simulated battery temperature in Celsius from /sys/class/power_supply/battery/temp
// (Android sysfs unit: tenths of degree C, e.g., 312 -> 31.2 C).
static float readBatteryTempC() {
    long long raw = 0;
    if (readLongFile("/sys/class/power_supply/battery/temp", &raw)) {
        float c = (raw > 1000) ? (raw / 1000.0f) : (raw / 10.0f);
        if (c >= 10.0f && c <= 65.0f) return c;
    }
    return 31.2f;
}

// Read real board thermal zones by keyword (falls back to derived temperature).
static bool readThermalZoneByHint(const char* hint1, const char* hint2, float* outC) {
    DIR* dir = opendir("/sys/class/thermal");
    if (!dir) return false;
    bool found = false;
    struct dirent* ent = nullptr;
    while ((ent = readdir(dir)) != nullptr) {
        if (std::strncmp(ent->d_name, "thermal_zone", 12) != 0) continue;
        std::string base = std::string("/sys/class/thermal/") + ent->d_name;
        std::string type;
        if (!readTrimmedFile(base + "/type", &type)) continue;
        std::string lower = type;
        for (char& ch : lower) {
            if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch - 'A' + 'a');
        }
        bool match = (hint1 && lower.find(hint1) != std::string::npos) ||
                     (hint2 && lower.find(hint2) != std::string::npos);
        if (!match) continue;
        long long raw = 0;
        if (readLongFile(base + "/temp", &raw)) {
            float c = (raw > 1000) ? (raw / 1000.0f) : static_cast<float>(raw);
            if (c >= 10.0f && c <= 105.0f) {
                *outC = c;
                found = true;
                break;
            }
        }
    }
    closedir(dir);
    return found;
}

struct LiveTemps {
    float skin;
    float battery;
    float cpuBig;
    float cpuMid;
    float cpuLittle;
    float gpu;
    float charger;
};

static LiveTemps sampleLiveTemps() {
    float bat = readBatteryTempC();

    float soc = 0.0f;
    bool hasSoc = readThermalZoneByHint("soc", "cpu", &soc);
    if (!hasSoc) soc = bat + 7.4f;
    // Keep reported phone SoC temperature in a realistic smartphone range
    float cpuBig = clampf(soc, bat + 3.0f, 68.0f);

    float gpuRaw = 0.0f;
    float gpu = readThermalZoneByHint("gpu", nullptr, &gpuRaw)
                    ? clampf(gpuRaw, bat + 2.0f, 65.0f)
                    : clampf(cpuBig - 2.3f, bat + 2.0f, 63.0f);

    float cpuMid = clampf(cpuBig - 1.4f, bat + 2.2f, 66.0f);
    float cpuLittle = clampf(cpuBig - 3.1f, bat + 1.5f, 62.0f);
    // Phone rear shell / skin sits slightly above battery temp and below SoC temp
    float skin = clampf(bat + 1.8f + (cpuBig - bat) * 0.14f, 25.0f, 52.0f);
    float charger = clampf(bat + 1.1f, 24.0f, 55.0f);

    // Round to 0.1 C like typical MTK thermal sensors
    auto round1 = [](float x) { return std::round(x * 10.0f) / 10.0f; };
    return {
        round1(skin),
        round1(bat),
        round1(cpuBig),
        round1(cpuMid),
        round1(cpuLittle),
        round1(gpu),
        round1(charger),
    };
}

static ThrottlingSeverity severityFor(float value, float light, float moderate, float severe,
                                      float critical, float emergency, float shutdown) {
    if (value >= shutdown) return ThrottlingSeverity::SHUTDOWN;
    if (value >= emergency) return ThrottlingSeverity::EMERGENCY;
    if (value >= critical) return ThrottlingSeverity::CRITICAL;
    if (value >= severe) return ThrottlingSeverity::SEVERE;
    if (value >= moderate) return ThrottlingSeverity::MODERATE;
    if (value >= light) return ThrottlingSeverity::LIGHT;
    return ThrottlingSeverity::NONE;
}

struct SensorSpec {
    TemperatureType type;
    const char* name;
    float light;
    float moderate;
    float severe;
    float critical;
    float emergency;
    float shutdown;
    float vr;
};

// MediaTek MT6983 / Redmi K50 Pro (matisse) thermal zone naming convention
static const SensorSpec kSensorSpecs[] = {
    {TemperatureType::SKIN,       "quiet_therm",      39.0f, 42.0f, 45.0f, 48.0f, 52.0f, 56.0f, 45.0f},
    {TemperatureType::BATTERY,    "battery",          40.0f, 43.0f, 46.0f, 50.0f, 55.0f, 60.0f, 46.0f},
    {TemperatureType::CPU,        "cpu_big_0",        70.0f, 78.0f, 85.0f, 92.0f, 98.0f, 105.0f, 85.0f},
    {TemperatureType::CPU,        "cpu_mid_0",        68.0f, 76.0f, 83.0f, 90.0f, 96.0f, 105.0f, 83.0f},
    {TemperatureType::CPU,        "cpu_little_0",     65.0f, 73.0f, 80.0f, 88.0f, 95.0f, 105.0f, 80.0f},
    {TemperatureType::GPU,        "gpu0",             65.0f, 72.0f, 80.0f, 88.0f, 95.0f, 105.0f, 80.0f},
    {TemperatureType::USB_PORT,   "charger_therm",    45.0f, 50.0f, 55.0f, 60.0f, 65.0f, 70.0f, 55.0f},
};

static float valueForSpecIndex(size_t idx, const LiveTemps& t) {
    switch (idx) {
        case 0: return t.skin;
        case 1: return t.battery;
        case 2: return t.cpuBig;
        case 3: return t.cpuMid;
        case 4: return t.cpuLittle;
        case 5: return t.gpu;
        case 6: return t.charger;
        default: return t.skin;
    }
}

static uint64_t readCpuThrottleState(int cpuId) {
    long long maxFreq = 0;
    long long curMax = 0;
    std::string base = "/sys/devices/system/cpu/cpu" + std::to_string(cpuId) + "/cpufreq/";
    if (!readLongFile(base + "cpuinfo_max_freq", &maxFreq) || maxFreq <= 0) return 0;
    if (!readLongFile(base + "scaling_max_freq", &curMax) || curMax <= 0) return 0;
    if (curMax >= maxFreq) return 0;
    long long dropPct = ((maxFreq - curMax) * 100) / maxFreq;
    if (dropPct >= 40) return 3;
    if (dropPct >= 25) return 2;
    if (dropPct >= 10) return 1;
    return 0;
}

static std::vector<CoolingDevice_2_0> buildCoolingDevices20() {
    uint64_t littleState = readCpuThrottleState(0);
    uint64_t bigState = readCpuThrottleState(4);
    std::vector<CoolingDevice_2_0> out;
    out.push_back({CoolingType::CPU,     "thermal-cpufreq-0", littleState});
    out.push_back({CoolingType::CPU,     "thermal-cpufreq-4", bigState});
    out.push_back({CoolingType::GPU,     "thermal-gpufreq-0", 0});
    out.push_back({CoolingType::BATTERY, "battery-charger",   0});
    return out;
}

static std::vector<CpuUsage> readCpuUsagesFromProc() {
    std::vector<CpuUsage> usages;
    std::ifstream ifs("/proc/stat");
    std::string line;
    while (std::getline(ifs, line)) {
        if (line.size() < 4 || line.compare(0, 3, "cpu") != 0) continue;
        if (line[3] < '0' || line[3] > '9') continue;
        std::istringstream iss(line);
        std::string name;
        uint64_t user = 0, nice = 0, system = 0, idle = 0, iowait = 0, irq = 0, softirq = 0, steal = 0;
        iss >> name >> user >> nice >> system >> idle >> iowait >> irq >> softirq >> steal;
        uint64_t active = user + nice + system + irq + softirq + steal;
        uint64_t total = active + idle + iowait;
        usages.push_back({name, active, total, true});
    }
    if (usages.empty()) {
        for (int i = 0; i < 8; ++i) {
            usages.push_back({"cpu" + std::to_string(i), 0, 0, true});
        }
    }
    return usages;
}

}  // namespace

// Methods from ::android::hardware::thermal::V1_0::IThermal follow.
Return<void> Thermal::getTemperatures(getTemperatures_cb _hidl_cb) {
    ThermalStatus status;
    status.code = ThermalStatusCode::SUCCESS;
    LiveTemps live = sampleLiveTemps();
    std::vector<Temperature_1_0> temperatures;
    // V1_0 only defines CPU(0), GPU(1), BATTERY(2), SKIN(3)
    for (size_t i = 0; i < 6; ++i) {
        const auto& spec = kSensorSpecs[i];
        Temperature_1_0 t;
        t.type = static_cast<::android::hardware::thermal::V1_0::TemperatureType>(spec.type);
        t.name = spec.name;
        t.currentValue = valueForSpecIndex(i, live);
        t.throttlingThreshold = spec.severe;
        t.shutdownThreshold = spec.shutdown;
        t.vrThrottlingThreshold = spec.vr;
        temperatures.push_back(t);
    }
    _hidl_cb(status, temperatures);
    return Void();
}

Return<void> Thermal::getCpuUsages(getCpuUsages_cb _hidl_cb) {
    ThermalStatus status;
    status.code = ThermalStatusCode::SUCCESS;
    std::vector<CpuUsage> cpu_usages = readCpuUsagesFromProc();
    _hidl_cb(status, cpu_usages);
    return Void();
}

Return<void> Thermal::getCoolingDevices(getCoolingDevices_cb _hidl_cb) {
    ThermalStatus status;
    status.code = ThermalStatusCode::SUCCESS;
    // Smartphones have no FAN_RPM cooling device; returning empty list is standard on Android phones.
    std::vector<CoolingDevice_1_0> cooling_devices;
    _hidl_cb(status, cooling_devices);
    return Void();
}

// Methods from ::android::hardware::thermal::V2_0::IThermal follow.
Return<void> Thermal::getCurrentTemperatures(bool filterType, TemperatureType type,
                                             getCurrentTemperatures_cb _hidl_cb) {
    ThermalStatus status;
    status.code = ThermalStatusCode::SUCCESS;
    LiveTemps live = sampleLiveTemps();
    std::vector<Temperature_2_0> temperatures;
    constexpr size_t kCount = sizeof(kSensorSpecs) / sizeof(kSensorSpecs[0]);
    for (size_t i = 0; i < kCount; ++i) {
        const auto& spec = kSensorSpecs[i];
        if (filterType && spec.type != type) continue;
        float val = valueForSpecIndex(i, live);
        Temperature_2_0 t;
        t.type = spec.type;
        t.name = spec.name;
        t.value = val;
        t.throttlingStatus = severityFor(val, spec.light, spec.moderate, spec.severe,
                                         spec.critical, spec.emergency, spec.shutdown);
        temperatures.push_back(t);
    }
    _hidl_cb(status, temperatures);
    return Void();
}

Return<void> Thermal::getTemperatureThresholds(bool filterType, TemperatureType type,
                                               getTemperatureThresholds_cb _hidl_cb) {
    ThermalStatus status;
    status.code = ThermalStatusCode::SUCCESS;
    std::vector<TemperatureThreshold> temperature_thresholds;
    constexpr size_t kCount = sizeof(kSensorSpecs) / sizeof(kSensorSpecs[0]);
    for (size_t i = 0; i < kCount; ++i) {
        const auto& spec = kSensorSpecs[i];
        if (filterType && spec.type != type) continue;
        TemperatureThreshold th;
        th.type = spec.type;
        th.name = spec.name;
        th.hotThrottlingThresholds = {{
            NAN,
            spec.light,
            spec.moderate,
            spec.severe,
            spec.critical,
            spec.emergency,
            spec.shutdown,
        }};
        th.coldThrottlingThresholds = {{NAN, NAN, NAN, NAN, NAN, NAN, NAN}};
        th.vrThrottlingThreshold = spec.vr;
        temperature_thresholds.push_back(th);
    }
    _hidl_cb(status, temperature_thresholds);
    return Void();
}

Return<void> Thermal::getCurrentCoolingDevices(bool filterType, CoolingType type,
                                               getCurrentCoolingDevices_cb _hidl_cb) {
    ThermalStatus status;
    status.code = ThermalStatusCode::SUCCESS;
    std::vector<CoolingDevice_2_0> all = buildCoolingDevices20();
    std::vector<CoolingDevice_2_0> out;
    for (const auto& c : all) {
        if (filterType && c.type != type) continue;
        out.push_back(c);
    }
    _hidl_cb(status, out);
    return Void();
}

Return<void> Thermal::registerThermalChangedCallback(const sp<IThermalChangedCallback>& callback,
                                                     bool filterType, TemperatureType type,
                                                     registerThermalChangedCallback_cb _hidl_cb) {
    ThermalStatus status;
    if (callback == nullptr) {
        status.code = ThermalStatusCode::FAILURE;
        status.debugMessage = "Invalid nullptr callback";
        LOG(ERROR) << status.debugMessage;
        _hidl_cb(status);
        return Void();
    }
    status.code = ThermalStatusCode::SUCCESS;
    std::lock_guard<std::mutex> _lock(thermal_callback_mutex_);
    if (std::any_of(callbacks_.begin(), callbacks_.end(), [&](const CallbackSetting& c) {
            return interfacesEqual(c.callback, callback);
        })) {
        status.code = ThermalStatusCode::FAILURE;
        status.debugMessage = "Same callback registered already";
        LOG(ERROR) << status.debugMessage;
    } else {
        callbacks_.emplace_back(callback, filterType, type);
    }
    _hidl_cb(status);
    return Void();
}

Return<void> Thermal::unregisterThermalChangedCallback(
    const sp<IThermalChangedCallback>& callback, unregisterThermalChangedCallback_cb _hidl_cb) {
    ThermalStatus status;
    if (callback == nullptr) {
        status.code = ThermalStatusCode::FAILURE;
        status.debugMessage = "Invalid nullptr callback";
        LOG(ERROR) << status.debugMessage;
        _hidl_cb(status);
        return Void();
    }
    status.code = ThermalStatusCode::SUCCESS;
    bool removed = false;
    std::lock_guard<std::mutex> _lock(thermal_callback_mutex_);
    callbacks_.erase(
        std::remove_if(callbacks_.begin(), callbacks_.end(),
                       [&](const CallbackSetting& c) {
                           if (interfacesEqual(c.callback, callback)) {
                               removed = true;
                               return true;
                           }
                           return false;
                       }),
        callbacks_.end());
    if (!removed) {
        status.code = ThermalStatusCode::FAILURE;
        status.debugMessage = "The callback was not registered before";
    }
    _hidl_cb(status);
    return Void();
}

}  // namespace implementation
}  // namespace V2_0
}  // namespace thermal
}  // namespace hardware
}  // namespace android
