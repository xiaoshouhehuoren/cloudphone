/*
 * g98-vmodem.c -- virtual AT modem for AOSP reference-ril (TCP loopback).
 *
 * reference-ril with "-p <port>" is a TCP *client*: it connects to
 * 127.0.0.1:<port>.  This daemon must therefore listen inside the Android
 * container's network namespace, which is why it ships as a static-ish
 * aarch64 binary started from an init .rc service (no python in the image).
 *
 * Emulates a China Mobile USIM that is registered on LTE with sane
 * MCC/MNC, LAC/CID and signal values, so TelephonyManager reports
 * SIM_STATE_READY + HOME service instead of the "no SIM / no service"
 * picture of a bare container.
 *
 * Build: see cloudphone/build/build-vmodem.sh
 */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define ICCID "89860012345678901234"
#define IMSI "460001234567890"
#define IMEI "861234567890123"
#define MSISDN "13800138000"
#define MCCMNC "46000"

static int g_port = 9106;
static char g_log[256] = "/data/local/tmp/g98-vmodem.log";

static void vlog(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void vlog(const char *fmt, ...) {
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    time_t t = time(NULL);
    struct tm tmv;
    localtime_r(&t, &tmv);
    FILE *f = fopen(g_log, "a");
    if (!f) return;
    fprintf(f, "%02d:%02d:%02d %s\n", tmv.tm_hour, tmv.tm_min, tmv.tm_sec, buf);
    fclose(f);
}

struct simfile {
    int id;
    const char *hex;
};

/* Only the EFs the reference-ril / framework actually read. */
static const struct simfile g_simfiles[] = {
    /* EF_ICCID is BCD-swapped: ICCID 89860012345678901234 is stored as the byte
     * string 98 68 00 21 43 65 87 09 21 43, i.e. "98680021436587092143". */
    {0x2FE2, "98680021436587092143"},   /* EF_ICCID */
    {0x6F07, "08296021014365870921"},   /* EF_IMSI (length prefix) */
    {0x6FAD, "00000002"},               /* EF_AD: data[3] low nibble = 2 */
    {0x6F46, "434D4343"},               /* EF_SPN = "CMCC" */
    {0x6F40, "0B91883100143800F0"},     /* EF_MSISDN */
    {0x6F7E, "62000A0140F20000000000"}, /* EF_LOCI */
    {0x6F74, "00"},
    {0x6F30, "00"},
    {0x6FB7, "00"},
    {0, NULL}};

static void append(char *out, size_t cap, const char *s) {
    size_t n = strlen(out);
    if (n + 1 >= cap) return;
    strncat(out, s, cap - n - 1);
}

/* AT+CRSM=<cmd>,<fileid>,<p1>,<p2>,<p3>[,<data>] */
static void crsm(const char *cmd, char *out, size_t cap) {
    const char *body = cmd + strlen("AT+CRSM=");
    const char *comma = strchr(body, ',');
    unsigned int fileid = 0;
    /* reference-ril formats every field of AT+CRSM with "%d
" (reference-ril.c:2068),
     * so <fileid> arrives in DECIMAL (EF_ICCID -> 12258), never as "2FE2".  Parsing it
     * as hex silently mismatched every lookup and made every SIM_IO return 6a82. */
    if (comma) fileid = (unsigned int)strtoul(comma + 1, NULL, 10);
    for (int i = 0; g_simfiles[i].hex; i++) {
        if ((unsigned int)g_simfiles[i].id == fileid) {
            char line[512];
            snprintf(line, sizeof(line), "\r\n+CRSM: 144,0,\"%s\"\r\n\r\nOK\r\n", g_simfiles[i].hex);
            append(out, cap, line);
            return;
        }
    }
    /* Unknown EF: "file not found" status word, still terminated with OK so
     * at_send_command_singleline() never blocks waiting for a terminator. */
    append(out, cap, "\r\n+CRSM: 106,130\r\n\r\nOK\r\n");
}

static int starts(const char *s, const char *p) { return strncmp(s, p, strlen(p)) == 0; }

static void respond(const char *cmd, char *out, size_t cap) {
    out[0] = 0;
    if (starts(cmd, "AT+CTEC?")) {
        /* current = 4 (LTE), preferred = 0x1f -> net2pmask[10] (LTE/GSM/WCDMA) */
        append(out, cap, "\r\n+CTEC: 4,1f\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CTEC=")) {
        /* tech indexes: 0 GSM, 1 WCDMA, 4 LTE -> supportedTechs 0x13 */
        append(out, cap, "\r\n+CTEC: 0,1,4\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CPIN?")) {
        append(out, cap, "\r\n+CPIN: READY\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CSQ")) {
        /* RIL_SignalStrength_v10 = 14 ints */
        append(out, cap, "\r\n+CSQ: 24,99,0,0,0,0,0,24,60,15,150,10,0,0\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+COPS=3,0;+COPS?")) {
        append(out, cap,
               "\r\n+COPS: 0,0,\"CHINA MOBILE\"\r\n"
               "+COPS: 0,1,\"CMCC\"\r\n"
               "+COPS: 0,2,\"" MCCMNC "\"\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+COPS?")) {
        append(out, cap, "\r\n+COPS: 0,0,\"CHINA MOBILE\",7\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CREG?")) {
        /* <AcT> must be the *RIL* RAT value here, not the 27.007 one:
           reference-ril copies the parsed field verbatim into the RIL response,
           so "7" (27.007 LTE) would surface as RADIO_TECH_EVDO_0 and make the
           framework build a CDMA CellIdentity. 0xe == 14 == RADIO_TECH_LTE. */
        append(out, cap, "\r\n+CREG: 2,1,\"0A21\",\"00C3A3F5\",e\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CGREG?")) {
        append(out, cap, "\r\n+CGREG: 1,1,\"0A21\",\"00C3A3F5\",e\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CEREG?")) {
        append(out, cap, "\r\n+CEREG: 1,1,\"0A21\",\"00C3A3F5\",e\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CGSN")) {
        append(out, cap, "\r\n" IMEI "\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CIMI")) {
        append(out, cap, "\r\n" IMSI "\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CRSM=")) {
        crsm(cmd, out, cap);
        return;
    }
    if (starts(cmd, "AT+CPMS")) {
        append(out, cap, "\r\n+CPMS: 0,50,0,50,0,50\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CFUN?")) {
        append(out, cap, "\r\n+CFUN: 1\r\n\r\nOK\r\n");
        return;
    }
    if (starts(cmd, "AT+CSMS")) {
        append(out, cap, "\r\n+CSMS: 1,1,1\r\n\r\nOK\r\n");
        return;
    }
    /* everything else: plain OK (setup commands, SMS/voice ops we do not model) */
    append(out, cap, "\r\nOK\r\n");
}

struct conn {
    int fd;
};

static void *serve(void *arg) {
    struct conn *c = (struct conn *)arg;
    int fd = c->fd;
    free(c);
    static const char banner[] = "\r\n";
    send(fd, banner, sizeof(banner) - 1, 0);
    vlog("CONNECTED fd=%d", fd);

    char buf[8192];
    size_t len = 0;
    for (;;) {
        char tmp[2048];
        ssize_t n = recv(fd, tmp, sizeof(tmp), 0);
        if (n <= 0) break;
        if (len + (size_t)n >= sizeof(buf)) len = 0;
        memcpy(buf + len, tmp, (size_t)n);
        len += (size_t)n;
        for (;;) {
            size_t cut = 0;
            while (cut < len && buf[cut] != '\r' && buf[cut] != '\n' && buf[cut] != '\0') cut++;
            if (cut >= len) break;
            char cmd[1024];
            size_t clen = cut < sizeof(cmd) - 1 ? cut : sizeof(cmd) - 1;
            memcpy(cmd, buf, clen);
            cmd[clen] = 0;
            memmove(buf, buf + cut + 1, len - cut - 1);
            len -= cut + 1;
            /* trim */
            char *s = cmd;
            while (*s == ' ' || *s == '\t') s++;
            size_t sl = strlen(s);
            while (sl && (s[sl - 1] == ' ' || s[sl - 1] == '\t')) s[--sl] = 0;
            if (!*s) continue;
            vlog("RX %s", s);
            char out[2048];
            respond(s, out, sizeof(out));
            if (out[0]) {
                if (send(fd, out, strlen(out), 0) < 0) goto done;
                vlog("TX %s", out);
            }
        }
    }
done:
    vlog("DISCONNECTED fd=%d", fd);
    close(fd);
    return NULL;
}

int main(int argc, char **argv) {
    if (argc > 1) g_port = atoi(argv[1]);
    if (argc > 2) snprintf(g_log, sizeof(g_log), "%s", argv[2]);

    int srv = socket(AF_INET, SOCK_STREAM, 0);
    if (srv < 0) { perror("socket"); return 1; }
    int one = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((unsigned short)g_port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(srv, (struct sockaddr *)&addr, sizeof(addr)) < 0) { perror("bind"); return 1; }
    if (listen(srv, 8) < 0) { perror("listen"); return 1; }
    vlog("listening on 127.0.0.1:%d", g_port);

    for (;;) {
        int fd = accept(srv, NULL, NULL);
        if (fd < 0) {
            if (errno == EINTR) continue;
            perror("accept");
            continue;
        }
        struct conn *c = malloc(sizeof(*c));
        if (!c) { close(fd); continue; }
        c->fd = fd;
        pthread_t th;
        if (pthread_create(&th, NULL, serve, c) != 0) { close(fd); free(c); continue; }
        pthread_detach(th);
    }
}
