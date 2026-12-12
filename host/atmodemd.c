/*
 * atmodemd.c -- virtual AT modem for AOSP reference-ril (private Unix socket).
 *
 * reference-ril with "-p <port>" is a TCP *client*: it connects to
 * 127.0.0.1:<port>.  This daemon must therefore listen inside the Android
 * container's network namespace, which is why it ships as a static-ish
 * aarch64 binary started from an init .rc service (no python in the image).
 *
 * Emulates a China Mobile USIM that is registered on LTE, so TelephonyManager
 * reports SIM_STATE_READY + HOME service instead of the "no SIM / no service"
 * picture of a bare container.
 *
 * Every machine gets its OWN subscriber identity: the ICCID/IMSI/IMEI/MSISDN
 * are read from a key=value file (argv[3], default /data/vendor/radio/modem.prop)
 * instead of being compiled in.  Five containers sharing one ICCID is itself a
 * fingerprint ("same SIM cloned into five handsets").  The file lives in /data,
 * which is a per-container bind mount, so an identity survives restarts and
 * never leaks between machines.
 *
 * Usage: atmodemd /data/vendor/radio/atmodem.sock [logfile] [identityfile]
 *
 * Only the exact socket above is accepted.  The radio:radio 0770 parent and
 * 0660 socket provide DAC isolation; SO_PEERCRED independently restricts
 * clients to radio(1001) or root(0).  No TCP listener is created.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

/* Defaults: a real-looking China Mobile USIM.  Overridden per container by the
 * identity file; kept here so the daemon also works when the file is missing
 * (e.g. a fresh container that has not been provisioned yet). */
static char g_iccid[32] = "89860012345678901234";
static char g_imsi[32] = "460003198765432";
static char g_imei[32] = "861234567890123";
static char g_msisdn[32] = "8613800138000";
static char g_spn[16] = "CMCC";
static char g_mccmnc[8] = "46000";
static char g_opl[32] = "CHINA MOBILE";
static char g_ops[16] = "CMCC";

static const char *g_socket_path = "/data/vendor/radio/atmodem.sock";
static char g_log[256] = "/data/vendor/radio/at.log";
static char g_idfile[256] = "/data/vendor/radio/modem.prop";

/* --- SIM elementary files, built at startup from the identity above ------- */

#define EF_ICCID_ID 0x2FE2
#define EF_IMSI_ID 0x6F07
#define EF_AD_ID 0x6FAD
#define EF_SPN_ID 0x6F46
#define EF_MSISDN_ID 0x6F40
#define EF_LOCI_ID 0x6F7E

static char g_ef_iccid[64];
static char g_ef_imsi[64];
static char g_ef_msisdn[64];
static char g_ef_spn[64];

/* TS 31.102 stores digits BCD-swapped: "89860012345678901234" is on the card
 * as 98 68 00 21 43 65 87 09 21 43.  An odd number of digits is padded with F
 * in the *high* nibble of the last byte. */
static void bcd_swap(const char *digits, char *out, size_t cap) {
    size_t n = strlen(digits), i = 0, o = 0;
    out[0] = 0;
    while (i + 1 < n && o + 3 < cap) {
        out[o++] = digits[i + 1];
        out[o++] = digits[i];
        out[o] = 0;
        i += 2;
    }
    if (i < n && o + 3 < cap) {
        out[o++] = 'F';
        out[o++] = digits[i];
        out[o] = 0;
    }
}

static void to_hex(const unsigned char *buf, size_t n, char *out, size_t cap) {
    static const char *H = "0123456789ABCDEF";
    size_t i, o = 0;
    for (i = 0; i < n && o + 3 < cap; i++) {
        out[o++] = H[(buf[i] >> 4) & 0xf];
        out[o++] = H[buf[i] & 0xf];
        out[o] = 0;
    }
    out[o] = 0;
}

static void build_efs(void) {
    bcd_swap(g_iccid, g_ef_iccid, sizeof(g_ef_iccid));

    /* EF_IMSI: 1 length byte (number of BCD bytes) followed by the BCD digits */
    {
        char body[64];
        size_t nbytes = (strlen(g_imsi) + 1) / 2;
        bcd_swap(g_imsi, body, sizeof(body));
        snprintf(g_ef_imsi, sizeof(g_ef_imsi), "%02X%s", (unsigned)nbytes, body);
    }

    /* EF_SPN: ASCII service provider name, optionally followed by a spare byte */
    {
        unsigned char buf[64];
        size_t n = strlen(g_spn);
        if (n > 32) n = 32;
        size_t i;
        for (i = 0; i < n; i++) buf[i] = (unsigned char)g_spn[i];
        buf[n] = 0x01;
        to_hex(buf, n + 1, g_ef_spn, sizeof(g_ef_spn));
    }

    /* EF_MSISDN: <len><TON/NPI 0x91><BCD number> */
    {
        char body[64];
        size_t nbytes = (strlen(g_msisdn) + 1) / 2;
        bcd_swap(g_msisdn, body, sizeof(body));
        snprintf(g_ef_msisdn, sizeof(g_ef_msisdn), "%02X91%s", (unsigned)(nbytes + 1), body);
    }
}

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

/* ---- identity file ------------------------------------------------------ */

static void copy_field(char *dst, size_t cap, const char *src) {
    size_t n = strlen(src);
    while (n && (src[n - 1] == '\r' || src[n - 1] == '\n' || src[n - 1] == ' ')) n--;
    if (n >= cap) n = cap - 1;
    memcpy(dst, src, n);
    dst[n] = 0;
}

static void load_identity(const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) {
        vlog("IDENTITY file %s not readable (errno=%d), using built-in defaults", path, errno);
        return;
    }
    char line[256];
    int n = 0;
    while (fgets(line, sizeof(line), f)) {
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = 0;
        char *k = line;
        while (*k == ' ' || *k == '\t') k++;
        char *v = eq + 1;
        while (*v == ' ' || *v == '\t') v++;
        if (!strcmp(k, "iccid")) copy_field(g_iccid, sizeof(g_iccid), v);
        else if (!strcmp(k, "imsi")) copy_field(g_imsi, sizeof(g_imsi), v);
        else if (!strcmp(k, "imei")) copy_field(g_imei, sizeof(g_imei), v);
        else if (!strcmp(k, "msisdn")) copy_field(g_msisdn, sizeof(g_msisdn), v);
        else if (!strcmp(k, "spn")) copy_field(g_spn, sizeof(g_spn), v);
        else if (!strcmp(k, "mccmnc")) copy_field(g_mccmnc, sizeof(g_mccmnc), v);
        else if (!strcmp(k, "oplong")) copy_field(g_opl, sizeof(g_opl), v);
        else if (!strcmp(k, "opshort")) copy_field(g_ops, sizeof(g_ops), v);
        else continue;
        n++;
    }
    fclose(f);
    vlog("IDENTITY loaded from %s (%d fields): iccid=%s imsi=%s imei=%s", path, n, g_iccid, g_imsi, g_imei);
}

/* ---- AT command handling ------------------------------------------------ */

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
    /* reference-ril formats every field of AT+CRSM with "%d" (reference-ril.c:2068),
     * so <fileid> arrives in DECIMAL (EF_ICCID -> 12258), never as "2FE2".  Parsing it
     * as hex silently mismatched every lookup and made every SIM_IO return 6a82. */
    if (comma) fileid = (unsigned int)strtoul(comma + 1, NULL, 10);
    const char *hex = NULL;
    switch (fileid) {
    case EF_ICCID_ID: hex = g_ef_iccid; break;
    case EF_IMSI_ID: hex = g_ef_imsi; break;
    case EF_SPN_ID: hex = g_ef_spn; break;
    case EF_MSISDN_ID: hex = g_ef_msisdn; break;
    case EF_AD_ID: hex = "00000002"; break;   /* data[3] low nibble = 2 */
    case EF_LOCI_ID: hex = "62000A0140F20000000000"; break;
    case 0x6F74: hex = "00"; break;
    case 0x6F30: hex = "00"; break;
    case 0x6FB7: hex = "00"; break;
    default: break;
    }
    if (hex) {
        char line[512];
        snprintf(line, sizeof(line), "\r\n+CRSM: 144,0,\"%s\"\r\n\r\nOK\r\n", hex);
        append(out, cap, line);
        return;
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
        char line[256];
        snprintf(line, sizeof(line),
                 "\r\n+COPS: 0,0,\"%s\"\r\n"
                 "+COPS: 0,1,\"%s\"\r\n"
                 "+COPS: 0,2,\"%s\"\r\n\r\nOK\r\n", g_opl, g_ops, g_mccmnc);
        append(out, cap, line);
        return;
    }
    if (starts(cmd, "AT+COPS?")) {
        char line[128];
        snprintf(line, sizeof(line), "\r\n+COPS: 0,0,\"%s\",7\r\n\r\nOK\r\n", g_opl);
        append(out, cap, line);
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
        char line[128];
        snprintf(line, sizeof(line), "\r\n%s\r\n\r\nOK\r\n", g_imei);
        append(out, cap, line);
        return;
    }
    if (starts(cmd, "AT+CIMI")) {
        char line[128];
        snprintf(line, sizeof(line), "\r\n%s\r\n\r\nOK\r\n", g_imsi);
        append(out, cap, line);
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
    uid_t uid;
    pid_t pid;
};

static void *serve(void *arg) {
    struct conn *c = (struct conn *)arg;
    int fd = c->fd;
    uid_t uid = c->uid;
    pid_t pid = c->pid;
    free(c);
    static const char banner[] = "\r\n";
    send(fd, banner, sizeof(banner) - 1, 0);
    vlog("CONNECTED fd=%d uid=%ld pid=%ld", fd, (long)uid, (long)pid);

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
    if (argc < 2 || strcmp(argv[1], g_socket_path) != 0) {
        fprintf(stderr, "Usage: atmodemd %s [logfile] [identityfile]\n", g_socket_path);
        return 2;
    }
    if (argc > 2) snprintf(g_log, sizeof(g_log), "%s", argv[2]);
    if (argc > 3) snprintf(g_idfile, sizeof(g_idfile), "%s", argv[3]);
    signal(SIGPIPE, SIG_IGN);

    load_identity(g_idfile);
    build_efs();
    vlog("EF iccid=%s imsi=%s spn=%s msisdn=%s", g_ef_iccid, g_ef_imsi, g_ef_spn, g_ef_msisdn);

    struct stat st;
    if (lstat(g_socket_path, &st) == 0) {
        if (!S_ISSOCK(st.st_mode)) {
            fprintf(stderr, "refusing to replace non-socket: %s\n", g_socket_path);
            return 1;
        }
        if (unlink(g_socket_path) < 0) { perror("unlink"); return 1; }
    } else if (errno != ENOENT) {
        perror("lstat"); return 1;
    }

    int srv = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (srv < 0) { perror("socket"); return 1; }
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", g_socket_path) >= (int)sizeof(addr.sun_path)) {
        fprintf(stderr, "socket path too long\n"); close(srv); return 1;
    }
    if (bind(srv, (struct sockaddr *)&addr, sizeof(addr)) < 0) { perror("bind"); close(srv); return 1; }
    if (chown(g_socket_path, 1001, 1001) < 0) { perror("chown"); close(srv); unlink(g_socket_path); return 1; }
    if (chmod(g_socket_path, 0660) < 0) { perror("chmod"); close(srv); unlink(g_socket_path); return 1; }
    if (stat(g_socket_path, &st) < 0 || st.st_uid != 1001 || st.st_gid != 1001 || (st.st_mode & 0777) != 0660) {
        fprintf(stderr, "socket ownership/mode verification failed\n");
        close(srv); unlink(g_socket_path); return 1;
    }
    if (listen(srv, 8) < 0) { perror("listen"); close(srv); unlink(g_socket_path); return 1; }
    vlog("listening on unix:%s mode=0660 uid=1001 peer=radio/root", g_socket_path);

    for (;;) {
        int fd = accept(srv, NULL, NULL);
        if (fd < 0) {
            if (errno == EINTR) continue;
            perror("accept");
            continue;
        }
        struct ucred cred;
        socklen_t cred_len = sizeof(cred);
        if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cred, &cred_len) < 0 ||
            cred_len != sizeof(cred) ||
            !(cred.uid == 0 || cred.uid == 1001)) {
            vlog("REJECTED peer credentials");
            close(fd);
            continue;
        }
        struct conn *c = malloc(sizeof(*c));
        if (!c) { close(fd); continue; }
        c->fd = fd;
        c->uid = cred.uid;
        c->pid = cred.pid;
        pthread_t th;
        if (pthread_create(&th, NULL, serve, c) != 0) { close(fd); free(c); continue; }
        pthread_detach(th);
    }
}
