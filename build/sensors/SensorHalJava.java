package com.g98.sensors;

import android.hardware.sensors.*;
import android.hardware.common.*;
import android.hardware.common.fmq.*;
import android.os.*;
import java.io.*;
import java.lang.reflect.*;
import java.nio.*;
import java.nio.channels.*;
import java.util.Random;

public class SensorHalJava {
    static synchronized void log(String s) {
        try {
            File lf = new File("/data/local/tmp/sensors_java.log");
            boolean append = !lf.exists() || lf.length() < 262144;
            try (FileOutputStream f = new FileOutputStream(lf, append)) {
                f.write((s + "\n").getBytes("UTF-8"));
            }
        } catch (Throwable t) {}
    }


    static class Trace {
        static final int N = 10;
        static final int[] TYPES = {1, 4, 2, 11, 9, 10, 5, 8, 6, 19};
        static final int MAGIC = 0x47393853;
        final int[] dims = new int[N];
        final int[] counts = new int[N];
        final long[][] ts = new long[N][];
        final float[][] vals = new float[N][];
        final int[] cursor = new int[N];
        final long[] lastPt = new long[N];
        long durationNs;
        long startNs;
        long stepBase;

        static int slotFor(int type) {
            for (int i = 0; i < N; i++) if (TYPES[i] == type) return i;
            return -1;
        }

        static Trace load(String path) {
            Trace t = new Trace();
            try (DataInputStream in = new DataInputStream(
                    new BufferedInputStream(new FileInputStream(path), 1 << 20))) {
                int magic = in.readInt();
                int ver = in.readInt();
                int count = in.readInt();
                t.durationNs = in.readLong();
                if (magic != MAGIC || ver != 1 || count <= 0 || t.durationNs <= 0) {
                    log("trace bad header magic=" + Integer.toHexString(magic) + " ver=" + ver
                        + " count=" + count + " dur=" + t.durationNs);
                    return null;
                }
                for (int k = 0; k < count; k++) {
                    int type = in.readInt();
                    int dim = in.readInt();
                    int n = in.readInt();
                    if (dim <= 0 || dim > 16 || n <= 0) {
                        log("trace bad block type=" + type + " dim=" + dim + " n=" + n);
                        return null;
                    }
                    long[] tts = new long[n];
                    float[] vv = new float[n * dim];
                    for (int i = 0; i < n; i++) {
                        tts[i] = in.readLong();
                        for (int j = 0; j < dim; j++) vv[i * dim + j] = in.readFloat();
                    }
                    int slot = slotFor(type);
                    if (slot < 0) {
                        log("trace skip type=" + type);
                        continue;
                    }
                    t.ts[slot] = tts;
                    t.vals[slot] = vv;
                    t.dims[slot] = dim;
                    t.counts[slot] = n;
                }
                int ready = 0;
                for (int i = 0; i < N; i++) if (t.counts[i] > 0) ready++;
                log("trace loaded " + path + " ready=" + ready + " dur=" + t.durationNs);
                return ready == N ? t : null;
            } catch (Throwable e) {
                log("trace load error: " + e);
                return null;
            }
        }

        // Returns the offset (sample * dim) for this sensor at wall-clock ts, or -1.
        int offset(int slot, long now) {
            int n = counts[slot];
            if (n <= 0 || durationNs <= 0) return -1;
            long pt = (now - startNs) % durationNs;
            if (pt < 0) pt += durationNs;
            if (pt < lastPt[slot]) {
                if (TYPES[slot] == 19) stepBase += (long) vals[slot][(n - 1) * dims[slot]];
                cursor[slot] = 0;
            }
            lastPt[slot] = pt;
            int c = cursor[slot];
            if (c >= n) c = n - 1;
            while (c + 1 < n && ts[slot][c + 1] <= pt) c++;
            cursor[slot] = c;
            return c * dims[slot];
        }

        float value(int slot, int off, int i) {
            float[] v = vals[slot];
            int o = off + i;
            return (o >= 0 && o < v.length) ? v[o] : 0.0f;
        }
    }

    // 手机实时传感器：手机浏览器把选中的传感器通过 dashboard 写进
    // /data/local/tmp/g98-sensors-live.bin，HAL 在这里读。
    // v1（180B，旧）：magic(int) ver(int) mask(int) wallMs(long) + 10 槽 x 4 float。
    // v2（276B）：额外带手机单调时钟，让事件时间戳回到"采样时刻"而不是"板子这一刻"：
    //   0 magic | 4 ver=2 | 8 mask | 12 rxBootNs | 20 phoneNowNs | 28 rttHalfNs
    //   36 40x float 值 | 196 10x int64 各槽采样时刻(手机 performance.now 纳秒)
    // 事件时刻 = rxBootNs - (phoneNowNs - slotMonoNs) - rttHalfNs，落在板子 BOOTTIME 时基上，
    // 与相机帧时间戳同源，避免"传感器比画面早/晚"的穿帮。
    static class Live {
        static final int MAGIC = 0x4739384C;  // "G98L"
        static final int SIZE_V1 = 12 + 8 + 10 * 16;
        static final int SIZE_V2 = 36 + 10 * 16 + 10 * 8;
        final int ver;
        final int mask;
        final long wallMs;         // 文件 mtime（板子墙钟），只用于新鲜度判断
        final long rxBootNs;       // 板子收到该包时的 CLOCK_BOOTTIME 纳秒
        final long phoneNowNs;     // 手机发该包时的 performance.now() 纳秒
        final long rttHalfNs;      // 单向网络延迟估计
        final float[][] slots = new float[10][4];
        final long[] monoNs = new long[10];   // 各槽采样时刻，0 表示未知
        final long readAt = System.currentTimeMillis();

        Live(int ver, int mask, long wallMs, long rxBootNs, long phoneNowNs, long rttHalfNs) {
            this.ver = ver;
            this.mask = mask;
            this.wallMs = wallMs;
            this.rxBootNs = rxBootNs;
            this.phoneNowNs = phoneNowNs;
            this.rttHalfNs = rttHalfNs;
        }

        boolean fresh() { return System.currentTimeMillis() - wallMs < 1500; }

        // 把某槽的采样时刻折算到板子 BOOTTIME；数据不可信时退回 "now"。
        long ts(int idx, long now) {
            long m = monoNs[idx];
            if (m <= 0 || phoneNowNs <= 0 || rxBootNs <= 0) return now;
            long age = phoneNowNs - m;
            if (age < 0 || age > 2000000000L) return now;
            long ets = rxBootNs - age - Math.max(0L, rttHalfNs);
            if (ets > now) ets = now;
            if (now - ets > 2000000000L) ets = now;
            return ets;
        }

        float[] get(int idx) {
            return ((mask >> idx) & 1) != 0 ? slots[idx] : null;
        }

        static Live read(String path) {
            byte[] buf = new byte[SIZE_V2];
            java.io.File f = new java.io.File(path);
            int n = 0;
            try (FileInputStream in = new FileInputStream(f)) {
                int r;
                while (n < SIZE_V2 && (r = in.read(buf, n, SIZE_V2 - n)) > 0) n += r;
            } catch (Throwable t) {
                return null;
            }
            if (n < SIZE_V1) return null;
            ByteBuffer b = ByteBuffer.wrap(buf).order(ByteOrder.LITTLE_ENDIAN);
            if (b.getInt(0) != MAGIC) return null;
            int ver = b.getInt(4);
            long mtime = f.lastModified();
            if (ver >= 2 && n >= SIZE_V2) {
                Live l = new Live(ver, b.getInt(8), mtime,
                                  b.getLong(12), b.getLong(20), b.getLong(28));
                for (int i = 0; i < 10; i++) {
                    for (int k = 0; k < 4; k++) l.slots[i][k] = b.getFloat(36 + i * 16 + k * 4);
                }
                for (int i = 0; i < 10; i++) l.monoNs[i] = b.getLong(196 + i * 8);
                return l;
            }
            if (ver == 1) {
                Live l = new Live(1, b.getInt(8), b.getLong(12), 0L, 0L, 0L);
                for (int i = 0; i < 10; i++) {
                    for (int k = 0; k < 4; k++) l.slots[i][k] = b.getFloat(20 + i * 16 + k * 4);
                }
                return l;
            }
            return null;
        }
    }

    public static class Hal extends ISensors.Stub {
        private final Object fmqLock = new Object();
        private MappedByteBuffer queue;
        private RandomAccessFile queueStream;
        private int quantum;
        private int readOff;
        private int writeOff;
        private int dataOff;
        private int flagOff;
        private int dataLen;
        private int capacity;
        private long queueAddr;
        private java.lang.Process futexProc;
        private volatile boolean active;
        private long lastLogSeq = -1;
        private Thread writer;
        private Trace trace;
        // 每台云手机以真机 trace 作骨架，但时间轴伸缩、三轴旋转、四元数朝向、
        // 低频漂移、各轴偏置、光照系数与噪声幅度都由该实例的独立随机种子决定，
        // 因此五台不是同一条曲线的平移，而是各自不同步态/朝向/基线。
        private static final String SEED_PATH = "/data/local/tmp/g98-sensors-seed.txt";
        private long devSeed;
        private long devShiftNs;
        private float devWarp = 1.0f;
        private final float[][] devBias = new float[N][4];
        private float devLightScale = 1.0f;
        private final float[] devNoiseScale = {1.0f, 1.0f, 1.0f};
        private final float[][] devRot = new float[3][3];
        private final float[] devQuat = {0.0f, 0.0f, 0.0f, 1.0f};
        private final float[][] devDriftAmp = new float[N][3];
        private final float[][] devDriftPeriod = new float[N][3];
        private final float[][] devDriftPhase = new float[N][3];
        private long eventSeq;
        private static final String LIVE_PATH = "/data/local/tmp/g98-sensors-live.bin";
        private volatile Live live;
        private long liveReadAt;
        private long liveEvents;
        private int sampleSeq;
        private final boolean[] liveLogged = new boolean[10];

        private static final int N = 10;
        private static final String[] TYPES_SHORT = {"acc", "gyro", "mag", "rv", "grav", "lin", "light", "prox", "pressure", "step"};
        private final int[] handles = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10};
        private final int[] types = {1, 4, 2, 11, 9, 10, 5, 8, 6, 19};
        private final String[] names = {
            "icm4x6xx Accelerometer", "icm4x6xx Gyroscope", "mmc56x3x Magnetometer",
            "Game Rotation Vector", "Gravity Sensor", "Linear Acceleration Sensor",
            "tcs3701 Ambient Light", "stk33502 Proximity",
            "bmp380 Pressure", "Step Counter"
        };
        private final String[] vendors = {
            "TDK-Invensense", "TDK-Invensense", "MEMSIC",
            "MTK", "MTK", "MTK",
            "ams AG", "Sensortek",
            "Bosch", "MTK"
        };
        // Redmi K50 / sensor-lab catalog values (icm4x6xx, mmc56x3x, tcs3701, stk33502); tcs3701 light maxRange=65535 lux
        private final float[] maxRanges = {156.906f, 34.907f, 3000.029f, 1.0f, 156.910f, 156.910f, 65535.0f, 5.0f, 1100.0f, 4294967296.0f};
        private final float[] resolutions = {0.004788f, 0.001065f, 0.0976f, 0.010000f, 0.010000f, 0.010000f, 0.010000f, 1.0f, 0.01f, 1.0f};
        private final float[] powers = {0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.1f, 0.1f, 0.1f, 0.1f};
        private final int[] minDelays = {5000, 5000, 10000, 5000, 5000, 5000, 0, 0, 0, 0};
        private final int[] flags = {0, 0, 0, 0, 0, 0, 2, 2, 0, 2};
        private final boolean[] enabled = new boolean[N + 1];
        private final long[] periodNs = new long[N + 1];
        private final long[] nextNs = new long[N + 1];
        private long stepCount = 0;
        private long nextStepNs = 0;

        private static boolean futexTried;
        private static Method futexMethod;
        private static boolean futexStatic;
        private static Object futexTarget;

        private static long bufferAddress(ByteBuffer b) {
            try {
                Field f = Class.forName("java.nio.Buffer").getDeclaredField("address");
                f.setAccessible(true);
                return f.getLong(b);
            } catch (Throwable t) {
                log("bufferAddress error: " + t);
                return 0;
            }
        }

        private static void initFutex() {
            if (futexTried) return;
            futexTried = true;
            try {
                Class<?> os = Class.forName("android.system.Os");
                futexMethod = os.getDeclaredMethod("futex", long.class, int.class, int.class, long.class, int.class);
                futexMethod.setAccessible(true);
                futexStatic = true;
                log("futex via android.system.Os");
                return;
            } catch (Throwable t) {
                log("Os.futex absent: " + t);
            }
            try {
                Class<?> lc = Class.forName("libcore.io.Linux");
                futexMethod = lc.getDeclaredMethod("futex", long.class, int.class, int.class, long.class, int.class);
                futexMethod.setAccessible(true);
                futexStatic = false;
                Class<?> lib = Class.forName("libcore.io.Libcore");
                Field f = lib.getField("os");
                futexTarget = f.get(null);
                log("futex via libcore.io.Linux");
                return;
            } catch (Throwable t) {
                log("Linux.futex absent: " + t);
            }
        }

        private void wakeFutex() {
            if (queueAddr == 0) return;
            try {
                initFutex();
                if (futexMethod == null) return;
                long addr = queueAddr + flagOff;
                try {
                    futexMethod.invoke(futexStatic ? null : futexTarget, addr, 129, 1, 0L, 0);
                } catch (Throwable t1) {
                    futexMethod.invoke(futexStatic ? null : futexTarget, addr, 1, 1, 0L, 0);
                }
            } catch (Throwable t) {
                log("wakeFutex error: " + t);
            }
        }

        private void startFutexHelper(int fd, int off) {
            try {
                if (futexProc != null) futexProc.destroy();
                try {
                    new ProcessBuilder("/system/bin/sh", "-c", "pkill -9 -x futexwake").start().waitFor();
                } catch (Throwable ignored) {}
                ProcessBuilder pb = new ProcessBuilder("/data/local/tmp/futexwake",
                        String.valueOf(android.os.Process.myPid()), String.valueOf(fd), String.valueOf(off));
                pb.redirectErrorStream(true);
                pb.redirectOutput(new File("/data/local/tmp/futexwake.log"));
                futexProc = pb.start();
                log("futex helper started");
            } catch (Throwable t) {
                log("futex helper error: " + t);
            }
        }

        private void mapQueue(MQDescriptor<Event, Byte> desc) {
            synchronized (fmqLock) {
                try {
                    if (desc == null || desc.handle == null || desc.handle.fds.length == 0) {
                        log("mapQueue no fd");
                        return;
                    }
                    ParcelFileDescriptor pfd = desc.handle.fds[0];
                    quantum = desc.quantum;
                    readOff = (int) desc.grantors[0].offset;
                    writeOff = (int) desc.grantors[1].offset;
                    dataOff = (int) desc.grantors[2].offset;
                    flagOff = (int) desc.grantors[3].offset;
                    dataLen = (int) desc.grantors[2].extent;
                    capacity = dataLen / quantum;
                    int mapLen = flagOff + 4;
                    queueStream = new RandomAccessFile("/proc/self/fd/" + pfd.getFd(), "rw");
                    queue = queueStream.getChannel().map(FileChannel.MapMode.READ_WRITE, 0, mapLen);
                    queue.order(ByteOrder.LITTLE_ENDIAN);
                    queueAddr = bufferAddress(queue);
                    startFutexHelper(pfd.getFd(), flagOff);
                    log("mapQueue fd=" + pfd.getFd() + " quantum=" + quantum + " cap=" + capacity
                        + " readOff=" + readOff + " writeOff=" + writeOff + " dataOff=" + dataOff + " flagOff=" + flagOff
                        + " addr=" + queueAddr);
                } catch (Throwable t) {
                    log("mapQueue error: " + t);
                }
            }
        }

        private int sensorIndex(int handle) {
            for (int i = 0; i < N; i++) if (handles[i] == handle) return i;
            return -1;
        }

        private void startWriter() {
            if (writer != null && writer.isAlive()) return;
            if (trace != null && trace.startNs == 0) trace.startNs = SystemClock.elapsedRealtimeNanos();
            writer = new Thread(new Runnable() {
                @Override public void run() {
                    log("writer start");
                    long seq = 0;
                    while (true) {
                        try {
                            boolean any = false;
                            long now = SystemClock.elapsedRealtimeNanos();
                            refreshLive(now);
                            for (int i = 0; i < N; i++) {
                                if (!enabled[handles[i]]) continue;
                                any = true;
                                long p = periodNs[handles[i]];
                                if (p <= 0) p = 200000000L;
                                if (now < nextNs[handles[i]]) continue;
                                nextNs[handles[i]] = now + p;
                                if (writeSensor(i, now)) seq++; else Thread.sleep(2);
                            }
                            if (!any) Thread.sleep(50);
                            else if ((seq % 200) == 0 && seq != lastLogSeq) {
                                lastLogSeq = seq;
                                log("writer seq=" + seq + " wp=" + queue.getLong(writeOff) + " rp=" + queue.getLong(readOff));
                            }
                            if (any) Thread.sleep(5);
                        } catch (Throwable t) {
                            log("writer error: " + t);
                            try { Thread.sleep(200); } catch (Throwable t2) {}
                        }
                    }
                }
            }, "g98-sensor-writer");
            writer.setDaemon(true);
            writer.start();
        }

        private void refreshLive(long now) {
            if (now - liveReadAt < 20000000L) return;   // 最多 50Hz 读一次文件
            liveReadAt = now;
            Live l = Live.read(LIVE_PATH);
            if (l != null && !l.fresh()) l = null;
            if (l != null && (live == null || l.mask != live.mask)) {
                StringBuilder sb = new StringBuilder("live mask=0x").append(Integer.toHexString(l.mask));
                for (int i = 0; i < N; i++) {
                    float[] v = l.get(i);
                    if (v == null) continue;
                    sb.append(" ").append(TYPES_SHORT[i]).append("=").append(v[0]).append(",").append(v[1]).append(",").append(v[2]);
                }
                log(sb.toString());
            }
            live = l;
        }

        private float[] liveValue(int idx) {
            Live l = live;
            if (l == null) return null;
            return l.get(idx);
        }

        private float pick(float[] lv, int k, int idx, int off) {
            if (lv != null && k < lv.length) {
                float v = lv[k];
                if ((idx == 6 || idx == 7 || idx == 8) && v < 0) v = 0;
                // 门户 /ws/sensor 推送频率 (~16Hz) 低于 App 采样率 (~45-50Hz)，
                // 若原样返回会导致连续多帧完全相等（uniq~25% 被判合成传感器）。
                // 对 IMU 通道同样叠加真机量级的微弱底噪并按器件分辨率量化，姿态与均值不变、唯一率 ~100%。
                return nz(idx, v);
            }
            if (off < 0) return 0.0f;
            float v;
            if (idx == 3) {
                v = quatComponent(off, k);                              // 旋转向量：独立朝向
            } else if (k < 3 && trace.dims[idx] >= 3) {
                v = rotatedComponent(idx, off, k);                       // 三轴旋转
            } else {
                v = trace.value(idx, off, k);
            }
            v += devBias[idx][k & 3];
            v += drift(idx, k);                                         // 低频独立漂移
            if (idx == 6) {
                // 室内环境光照合理化：trace 室外强光段（>1000 lux）乘缩放因子后可达 2200+ lux，
                // 会触发微信人脸炫彩反光 SDK 误判强光环境或光感异常。压到正常室内 45~340 lux 区间同时保留自然波动。
                v *= devLightScale;
                if (v > 340.0f) v = 120.0f + (v % 220.0f);
                if (v < 35.0f) v = 45.0f + (v * 0.5f);
            }
            if ((idx == 6 || idx == 7 || idx == 8) && v < 0) v = 0;      // 非负量
            v = nz(idx, v);                                              // 器件本底噪声
            return v;
        }

        // 3x3 随机旋转（yaw 较大、pitch/roll 较小），让各轴曲线不是同一组数。
        private float rotatedComponent(int idx, int off, int k) {
            float x = trace.value(idx, off, 0);
            float y = trace.value(idx, off, 1);
            float z = trace.value(idx, off, 2);
            return devRot[k][0] * x + devRot[k][1] * y + devRot[k][2] * z;
        }

        // Android ROTATION_VECTOR: values[0..3] = x,y,z,w。把每台自己的固定四元数
        // 左乘到 trace 四元数上，得到不同设备朝向而不破坏单位性。
        private float quatComponent(int off, int k) {
            float x = trace.value(3, off, 0), y = trace.value(3, off, 1);
            float z = trace.value(3, off, 2), w = trace.value(3, off, 3);
            float ox = devQuat[0], oy = devQuat[1], oz = devQuat[2], ow = devQuat[3];
            float rx = ow * x + ox * w + oy * z - oz * y;
            float ry = ow * y - ox * z + oy * w + oz * x;
            float rz = ow * z + ox * y - oy * x + oz * w;
            float rw = ow * w - ox * x - oy * y - oz * z;
            if (k == 0) return rx;
            if (k == 1) return ry;
            if (k == 2) return rz;
            return rw;
        }

        // 每台独立的多周期低频漂移：同一真机骨架在不同设备上基线不会完全重合。
        private float drift(int idx, int k) {
            if (idx == 3 || idx == 9) return 0.0f;
            int kk = Math.min(k, 2);
            double t = SystemClock.elapsedRealtimeNanos() / 1000000000.0;
            double d = 0.0;
            for (int j = 0; j < 3; j++) {
                float a = devDriftAmp[idx][j];
                if (a == 0.0f) continue;
                double ph = devDriftPhase[idx][j] + t / Math.max(30.0f, devDriftPeriod[idx][j]) * Math.PI * 2.0;
                d += a * Math.sin(ph) / (1.0 + j * 1.7);
            }
            return (float) d * (kk == 0 ? 1.0f : (kk == 1 ? 0.7f : 0.5f));
        }

        // 真机 IMU 有本底噪声和量化网格：原样回放 trace 会让 |a| 几乎恒定、标准差≈0，
        // 合成传感器检测（短时间内 sd 过小 / 取值过于离散）一抓就中。这里按类型叠高斯噪声
        // 再量化到该器件的分辨率，均值不变、方差与真机同量级。
        private final java.util.Random noiseRnd = new java.util.Random(0x5EED ^ devSeed);
        private float nz(int idx, float v) {
            int type = (idx >= 0 && idx < types.length) ? types[idx] : -1;
            double sd;
            float q;
            if (type == 1) { sd = 0.035 * devNoiseScale[0]; q = 0.004788f; }   // 加速度 m/s^2（K50 IMU 约 4.8e-3 分辨率）
            else if (type == 4) { sd = 0.004 * devNoiseScale[1]; q = 0.001065f; } // 陀螺 rad/s
            else if (type == 2) { sd = 0.9 * devNoiseScale[2]; q = 0.0625f; }    // 磁力 uT
            else return v;
            double g = noiseRnd.nextGaussian() * sd;
            return Math.round((v + (float) g) / q) * q;
        }

        // 时间轴先加本机相位，再按本机速度伸缩，最后对 trace 时长取模。
        private int curveOffset(int idx, long ts) {
            if (trace == null || trace.durationNs <= 0) return -1;
            long e = ts - trace.startNs + devShiftNs;
            if (e < 0) e = 0;
            long p = (long) (e * (double) devWarp) % trace.durationNs;
            if (p < 0) p += trace.durationNs;
            return trace.offset(idx, trace.startNs + p);
        }

        private static long fnv(String s) {
            long h = 0xcbf29ce484222325L;
            for (int i = 0; i < s.length(); i++) {
                h ^= s.charAt(i);
                h *= 0x100000001b3L;
            }
            return h;
        }

        // 以实例名（/data/local/tmp/g98-sensors-seed.txt）为种子：trace 起始相位 +
        // 每个传感器的固定偏置/光照系数都确定性地随机，重启后保持同一台设备的“人格”。
        private void initDeviceVariation() {
            String id = "";
            try (DataInputStream in = new DataInputStream(new FileInputStream(SEED_PATH))) {
                byte[] b = new byte[64];
                int n = in.read(b);
                if (n > 0) id = new String(b, 0, n, "UTF-8").trim();
            } catch (Throwable t) {}
            if (id.isEmpty()) {
                try { id = Build.getSerial(); } catch (Throwable t) { id = null; }
                if (id == null) id = "";
            }
            if (id.isEmpty()) id = "g98";
            devSeed = fnv(id);
            Random r = new Random(devSeed);
            if (trace != null && trace.durationNs > 0) devShiftNs = (long) (r.nextDouble() * trace.durationNs);
            devBias[0][0] = (float) ((r.nextDouble() - 0.5) * 0.7);   // accel ±0.35 m/s^2
            devBias[0][1] = (float) ((r.nextDouble() - 0.5) * 0.7);
            devBias[0][2] = (float) ((r.nextDouble() - 0.5) * 0.7);
            devBias[1][0] = (float) ((r.nextDouble() - 0.5) * 0.06);  // gyro ±0.03 rad/s
            devBias[1][1] = (float) ((r.nextDouble() - 0.5) * 0.06);
            devBias[1][2] = (float) ((r.nextDouble() - 0.5) * 0.06);
            devBias[2][0] = (float) ((r.nextDouble() - 0.5) * 8.0);   // mag ±4 uT
            devBias[2][1] = (float) ((r.nextDouble() - 0.5) * 8.0);
            devBias[2][2] = (float) ((r.nextDouble() - 0.5) * 8.0);
            devBias[4][0] = (float) ((r.nextDouble() - 0.5) * 0.4);   // gravity ±0.2
            devBias[4][1] = (float) ((r.nextDouble() - 0.5) * 0.4);
            devBias[4][2] = (float) ((r.nextDouble() - 0.5) * 0.4);
            devBias[5][0] = (float) ((r.nextDouble() - 0.5) * 0.4);   // linear acc ±0.2
            devBias[5][1] = (float) ((r.nextDouble() - 0.5) * 0.4);
            devBias[5][2] = (float) ((r.nextDouble() - 0.5) * 0.4);
            devBias[8][0] = (float) ((r.nextDouble() - 0.5) * 12.0);  // pressure ±6 hPa
            devLightScale = (float) (0.55 + r.nextDouble() * 0.95);   // light 0.55x .. 1.5x

            // 每台独立的时间伸缩：同一段 trace 在不同设备上播放速度不同，
            // 仅此一项就使采样点不再一一对应。
            devWarp = (float) (0.78 + r.nextDouble() * 0.50);          // 0.78x .. 1.28x
            devNoiseScale[0] = (float) (0.70 + r.nextDouble() * 0.90); // acc 噪声 0.7 .. 1.6x
            devNoiseScale[1] = (float) (0.70 + r.nextDouble() * 0.90); // gyro
            devNoiseScale[2] = (float) (0.70 + r.nextDouble() * 0.90); // mag

            // 三轴随机安装角：yaw 最大 ±35°，pitch/roll 最大 ±14°。
            double yaw = (r.nextDouble() - 0.5) * 1.22;
            double pitch = (r.nextDouble() - 0.5) * 0.49;
            double roll = (r.nextDouble() - 0.5) * 0.49;
            double cy = Math.cos(yaw), sy = Math.sin(yaw);
            double cp = Math.cos(pitch), sp = Math.sin(pitch);
            double cr = Math.cos(roll), sr = Math.sin(roll);
            devRot[0][0] = (float) (cy * cp); devRot[0][1] = (float) (cy * sp * sr - sy * cr); devRot[0][2] = (float) (cy * sp * cr + sy * sr);
            devRot[1][0] = (float) (sy * cp); devRot[1][1] = (float) (sy * sp * sr + cy * cr); devRot[1][2] = (float) (sy * sp * cr - cy * sr);
            devRot[2][0] = (float) (-sp);     devRot[2][1] = (float) (cp * sr);                 devRot[2][2] = (float) (cp * cr);

            // rotation vector 的固定朝向偏移（同样由 yaw/pitch/roll 得到，保持单位四元数）。
            double hy = yaw * 0.5, hp = pitch * 0.5, hr = roll * 0.5;
            double cwy = Math.cos(hy), swy = Math.sin(hy);
            double cpp = Math.cos(hp), spp = Math.sin(hp);
            double crr = Math.cos(hr), srr = Math.sin(hr);
            devQuat[3] = (float) (cwy * cpp * crr + swy * spp * srr);
            devQuat[0] = (float) (cwy * cpp * srr - swy * spp * crr);
            devQuat[1] = (float) (swy * cpp * srr + cwy * spp * crr);
            devQuat[2] = (float) (swy * cpp * crr - cwy * spp * srr);

            // 低频漂移：每个传感器、每个轴各 3 个不同周期/相位，幅度按类型分档。
            float[] baseAmp = {0.060f, 0.0050f, 1.80f, 0.0f, 0.035f, 0.035f, 0.050f, 0.0f, 0.80f, 0.0f};
            for (int i = 0; i < N; i++) {
                for (int j = 0; j < 3; j++) {
                    devDriftAmp[i][j] = (float) (baseAmp[i] * (0.35 + r.nextDouble() * 0.65));
                    devDriftPeriod[i][j] = (float) (150.0 + r.nextDouble() * 750.0);
                    devDriftPhase[i][j] = (float) (r.nextDouble() * Math.PI * 2.0);
                }
            }
            log("device variation id=" + id + " seed=" + Long.toHexString(devSeed)
                + " shiftMs=" + (devShiftNs / 1000000L) + " warp=" + devWarp
                + " lightScale=" + devLightScale
                + " rotDeg=" + Math.round(yaw * 57.2958) + "/" + Math.round(pitch * 57.2958) + "/" + Math.round(roll * 57.2958)
                + " noise=" + devNoiseScale[0] + "," + devNoiseScale[1] + "," + devNoiseScale[2]
                + " accBias=" + devBias[0][0] + "," + devBias[0][1] + "," + devBias[0][2]);
        }

        private void putFloat(int base, int off, float v) {
            queue.putFloat(base + off, v);
        }

        private boolean writeSensor(int idx, long ts) {
            synchronized (fmqLock) {
            if (queue == null) return false;
            int handle = handles[idx];
            int type = types[idx];
            long wp = queue.getLong(writeOff);
            long rp = queue.getLong(readOff);
            java.lang.invoke.VarHandle.acquireFence();
            // AOSP FMQ read/write pointers are byte counters (multiples of quantum), NOT element counts.
            if (dataLen <= 0 || quantum <= 0 || (wp % quantum) != 0 || (rp % quantum) != 0) return false;
            if (wp < rp || (wp - rp) >= (long)(dataLen - quantum)) return false;   // reader behind: never overwrite unread slots
            int base = dataOff + (int)(wp % dataLen);
            for (int i = 0; i < quantum; i++) queue.put(base + i, (byte) 0);
            // 手机实时值带自己的采样时刻：事件时间戳要回推到采样瞬间，
            // 才能和相机帧（也用采集时刻）落在同一条时间轴上。
            float[] lv = liveValue(idx);
            Live lsnap = live;
            long ets = (lv != null && lsnap != null) ? lsnap.ts(idx, ts) : ts;
            queue.putLong(base, ets);
            queue.putInt(base + 8, handle);
            queue.putInt(base + 12, type);
            int off = curveOffset(idx, ts);
            if (trace != null && off >= 0 && eventSeq < 20) {
                StringBuilder sb = new StringBuilder("evt type=").append(type);
                int dim = Math.min(3, trace.dims[idx]);
                for (int k = 0; k < dim; k++) sb.append(" ").append(trace.value(idx, off, k));
                log(sb.toString());
                eventSeq++;
            }
            if (lv != null && (!liveLogged[idx] || (++liveEvents % 500) == 0)) {
                if (!liveLogged[idx]) liveLogged[idx] = true;
                log("live type=" + type + " v=" + lv[0] + "," + lv[1] + "," + lv[2]
                    + " ageMs=" + ((ts - ets) / 1000000L));
            }
            if (off >= 0 || lv != null) {
                if (type == 5 || type == 6 || type == 8) {
                    queue.put(base + 16, (byte) 4);
                    putFloat(base, 24, pick(lv, 0, idx, off));
                } else if (type == 19) {
                    queue.put(base + 16, (byte) 5);
                    queue.putLong(base + 24, trace.stepBase + (long) trace.value(idx, off, 0));
                } else if (type == 11) {
                    // ROTATION_VECTOR 必须用 EventPayload.Tag.data(10) 的 16 float 负载：
                    // values[0..3]=四元数，values[4]=航向精度(rad)。写 Tag.vec4(1) 会让
                    // SensorService 在 pollFmq 里 get<Tag::data>() 断言失败并 SIGABRT。
                    queue.put(base + 16, (byte) 10);
                    putFloat(base, 24, pick(lv, 0, idx, off));
                    putFloat(base, 28, pick(lv, 1, idx, off));
                    putFloat(base, 32, pick(lv, 2, idx, off));
                    putFloat(base, 36, pick(lv, 3, idx, off));
                    putFloat(base, 40, 0.05f);
                } else {
                    queue.put(base + 16, (byte) 0);
                    putFloat(base, 24, pick(lv, 0, idx, off));
                    putFloat(base, 28, pick(lv, 1, idx, off));
                    putFloat(base, 32, pick(lv, 2, idx, off));
                    // 周期性打出"补偿后"的加速度采样：五台各自 seed 不同，
                    // 这些值必须逐台不同，用于验证随机化真的落到事件上。
                    if (type == 1 && (sampleSeq++ % 150) == 0) {
                        log("sample acc=" + pick(lv, 0, idx, off) + "," + pick(lv, 1, idx, off)
                                + "," + pick(lv, 2, idx, off) + " n=" + sampleSeq);
                    }
                }
            } else {
                double t = ts / 1000000000.0;
                if (type == 5 || type == 6 || type == 8) {
                    queue.put(base + 16, (byte) 4);
                    float v = type == 5 ? 300.0f : (type == 6 ? 1013.25f : 5.0f);
                    putFloat(base, 24, v);
                } else if (type == 19) {
                    if (ts > nextStepNs) {
                        stepCount++;
                        nextStepNs = ts + 1000000000L;
                    }
                    queue.put(base + 16, (byte) 5);
                    queue.putLong(base + 24, stepCount);
                } else if (type == 11) {
                    // 同 live 分支：ROTATION_VECTOR 走 Tag.data(10)，四元数 + 精度都在 16 float 数组里
                    queue.put(base + 16, (byte) 10);
                    putFloat(base, 24, 0.0f);
                    putFloat(base, 28, 0.0f);
                    putFloat(base, 32, 0.0f);
                    putFloat(base, 36, 1.0f);
                    putFloat(base, 40, 0.05f);
                } else {
                    queue.put(base + 16, (byte) 0);
                    if (type == 1) {
                        putFloat(base, 24, 0.0f); putFloat(base, 28, 0.0f); putFloat(base, 32, 9.80665f);
                    } else if (type == 4) {
                        putFloat(base, 24, (float)(0.02 * Math.sin(t)));
                        putFloat(base, 28, (float)(0.02 * Math.cos(t)));
                        putFloat(base, 32, 0.005f);
                    } else if (type == 2) {
                        putFloat(base, 24, 22.0f); putFloat(base, 28, 0.0f); putFloat(base, 32, -42.0f);
                    } else if (type == 9) {
                        putFloat(base, 24, 0.0f); putFloat(base, 28, 0.0f); putFloat(base, 32, 9.80665f);
                    } else {
                        putFloat(base, 24, 0.0f); putFloat(base, 28, 0.0f); putFloat(base, 32, 0.0f);
                    }
                }
            }
            // ARM: make the payload visible before SensorService sees the new write byte offset.
            java.lang.invoke.VarHandle.fullFence();
            queue.putLong(writeOff, wp + quantum);
            java.lang.invoke.VarHandle.fullFence();
            queue.putInt(flagOff, 1);
            wakeFutex();
            return true;
            }
        }

        @Override public int getInterfaceVersion() { return 1; }

        @Override public SensorInfo[] getSensorsList() {
            SensorInfo[] out = new SensorInfo[N];
            String[] typeNames = {
                "android.sensor.accelerometer", "android.sensor.gyroscope", "android.sensor.magnetic_field",
                "android.sensor.rotation_vector", "android.sensor.gravity", "android.sensor.linear_acceleration",
                "android.sensor.light", "android.sensor.proximity", "android.sensor.pressure", "android.sensor.step_counter"
            };
            for (int i = 0; i < N; i++) {
                SensorInfo s = new SensorInfo();
                s.sensorHandle = handles[i];
                s.name = names[i];
                s.vendor = vendors[i];
                s.version = 1;
                s.type = types[i];
                s.typeAsString = typeNames[i];
                s.maxRange = maxRanges[i];
                s.resolution = resolutions[i];
                s.power = powers[i];
                s.minDelayUs = minDelays[i];
                s.fifoReservedEventCount = 0;
                s.fifoMaxEventCount = 0;
                s.requiredPermission = "";
                s.maxDelayUs = 0;
                s.flags = flags[i];
                out[i] = s;
            }
            log("getSensorsList -> " + N);
            return out;
        }

        @Override public void initialize(MQDescriptor<Event, Byte> eventQueueDescriptor,
                                         MQDescriptor<Integer, Byte> wakeLockDescriptor,
                                         ISensorsCallback sensorsCallback) {
            log("initialize called");
            mapQueue(eventQueueDescriptor);
            trace = Trace.load("/data/local/tmp/g98_sensors_trace.bin");
            initDeviceVariation();
            try {
                log("event quantum=" + eventQueueDescriptor.quantum + " flags=" + eventQueueDescriptor.flags
                    + " grantors=" + eventQueueDescriptor.grantors.length);
                for (int i = 0; i < eventQueueDescriptor.grantors.length; i++) {
                    GrantorDescriptor g = eventQueueDescriptor.grantors[i];
                    log("event grantor[" + i + "] fdIndex=" + g.fdIndex + " offset=" + g.offset + " extent=" + g.extent);
                }
                log("wake quantum=" + wakeLockDescriptor.quantum + " flags=" + wakeLockDescriptor.flags);
            } catch (Throwable t) {
                log("initialize log error: " + t);
            }
        }

        @Override public void activate(int sensorHandle, boolean enable) {
            log("activate handle=" + sensorHandle + " enabled=" + enable);
            int i = sensorIndex(sensorHandle);
            if (i >= 0) {
                enabled[sensorHandle] = enable;
                nextNs[sensorHandle] = SystemClock.elapsedRealtimeNanos();
            }
            active = false;
            for (int j = 0; j < N; j++) if (enabled[handles[j]]) active = true;
            if (active) startWriter();
        }
        @Override public void batch(int sensorHandle, long samplingPeriodNs, long maxReportLatencyNs) {
            log("batch handle=" + sensorHandle + " period=" + samplingPeriodNs + " latency=" + maxReportLatencyNs);
            if (samplingPeriodNs > 0) periodNs[sensorHandle] = odrLadder(samplingPeriodNs);
        }

        /**
         * icm4x6xx / mmc56x3x 这一代器件只有三档硬 ODR（200Hz / 50Hz / 5Hz），HAL 不接受
         * 任意采样周期：请求落在两档之间时向上取整到更慢的一档。SensorService 传下来的是
         * 所有连接里的最小周期（系统旋转监听常驻 66.7ms），若不在这里落到实际档位，
         * 5Hz 的请求会被 66.7ms 的系统连接拖着走成 15Hz —— 真机不会出现这种"请求不生效"。
         */
        private long odrLadder(long ns) {
            if (ns <= 5000000L) return 5000000L;      // 200Hz
            if (ns <= 20000000L) return 20000000L;    // 50Hz
            return 200000000L;                        // 5Hz
        }
        @Override public void flush(int sensorHandle) {
            log("flush handle=" + sensorHandle);
            synchronized (fmqLock) {
                try {
                    if (queue == null) return;
                    long wp = queue.getLong(writeOff);
                    long rp = queue.getLong(readOff);
                    java.lang.invoke.VarHandle.acquireFence();
                    if (dataLen <= 0 || quantum <= 0 || (wp % quantum) != 0 || (rp % quantum) != 0) return;
                    if (wp < rp || (wp - rp) >= (long)(dataLen - quantum)) {
                        log("flush skip queue full wp=" + wp + " rp=" + rp);
                        return;
                    }
                    int base = dataOff + (int)(wp % dataLen);
                    for (int i = 0; i < quantum; i++) queue.put(base + i, (byte) 0);
                    queue.putLong(base, SystemClock.elapsedRealtimeNanos());
                    queue.putInt(base + 8, sensorHandle);
                    queue.putInt(base + 12, 0);
                    queue.put(base + 16, (byte) 3);
                    queue.putInt(base + 24, 1);
                    // ARM: make flush event payload visible before advancing writePtr (byte offset).
                    java.lang.invoke.VarHandle.fullFence();
                    queue.putLong(writeOff, wp + quantum);
                    java.lang.invoke.VarHandle.fullFence();
                    queue.putInt(flagOff, 1);
                    wakeFutex();
                } catch (Throwable t) { log("flush error: " + t); }
            }
        }
        @Override public void injectSensorData(Event event) {
            log("inject handle=" + event.sensorHandle + " type=" + event.sensorType);
        }
        @Override public void setOperationMode(int mode) { log("setOperationMode=" + mode); }
        @Override public int configDirectReport(int sensorHandle, int channelHandle, int rate) {
            log("configDirectReport handle=" + sensorHandle + " channel=" + channelHandle + " rate=" + rate);
            return 0;
        }
        @Override public int registerDirectChannel(ISensors.SharedMemInfo mem) { log("registerDirectChannel"); return -1; }
        @Override public void unregisterDirectChannel(int channelHandle) { log("unregisterDirectChannel=" + channelHandle); }
    }

    static final String NAME = "android.hardware.sensors.ISensors/default";

    public static void main(String[] args) throws Exception {
        log("main start");
        Class<?> sm = Class.forName("android.os.ServiceManager");
        Method add = sm.getMethod("addService", String.class, IBinder.class);
        Method get = sm.getMethod("getService", String.class);
        Method check = null;
        try { check = sm.getMethod("checkService", String.class); } catch (Throwable ignored) {}
        Object hal = new Hal();
        // Add exactly once. On this platform addService(String, IBinder) is void, so the
        // return value says nothing; calling it 120 times just re-registers the name and
        // made the log look like a failure while the service was already live.
        add.invoke(null, NAME, hal);
        boolean ok = false;
        for (int i = 0; i < 60; i++) {
            Object svc = null;
            try { svc = get.invoke(null, NAME); } catch (Throwable ignored) {}
            if (svc == null && check != null) {
                try { svc = check.invoke(null, NAME); } catch (Throwable ignored) {}
            }
            if (svc != null) {
                ok = true;
                log("addService ok (getService returned " + (svc == hal ? "our binder" : svc.getClass().getName()) + ")");
                break;
            }
            Thread.sleep(250);
        }
        if (!ok) log("addService FAILED: getService still null");
        while (true) Thread.sleep(1000);
    }
}
