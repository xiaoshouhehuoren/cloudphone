#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc != 4 || strcmp(argv[1], "/data/vendor/radio/atmodem.sock") != 0) {
        fprintf(stderr, "usage: at_unix_client /data/vendor/radio/atmodem.sock UID GID\n");
        return 2;
    }
    uid_t uid = (uid_t)strtoul(argv[2], NULL, 10);
    gid_t gid = (gid_t)strtoul(argv[3], NULL, 10);
    if (!((uid == 0 && gid == 0) || (uid == 1001 && gid == 1001) ||
          (uid == 2000 && gid == 1001))) {
        fprintf(stderr, "identity outside fixed test matrix\n");
        return 2;
    }
    if (getuid() != 0) { fprintf(stderr, "root launcher required\n"); return 2; }
    if (setgroups(0, NULL) < 0 || setresgid(gid, gid, gid) < 0 ||
        setresuid(uid, uid, uid) < 0) { perror("set identity"); return 1; }
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) { perror("socket"); return 1; }
    struct sockaddr_un addr; memset(&addr, 0, sizeof(addr)); addr.sun_family = AF_UNIX;
    snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", argv[1]);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        printf("CONNECT_ERROR errno=%d uid=%lu gid=%lu\n", errno, (unsigned long)uid, (unsigned long)gid);
        close(fd); return 3;
    }
    printf("CONNECT_OK uid=%lu gid=%lu\n", (unsigned long)uid, (unsigned long)gid);
    alarm(10);
    if (send(fd, "AT\r", 3, 0) != 3) { perror("send AT"); close(fd); return 1; }
    char buf[1025]; size_t used = 0;
    for (;;) {
        ssize_t n = recv(fd, buf + used, sizeof(buf) - 1 - used, 0);
        if (n == 0) { printf("CHANNEL_CLOSED_BEFORE_OK uid=%lu gid=%lu\n", (unsigned long)uid, (unsigned long)gid); close(fd); return 4; }
        if (n < 0) { perror("recv"); close(fd); return 1; }
        used += (size_t)n; buf[used] = 0;
        if (strstr(buf, "\r\nOK\r\n")) { printf("AT_OK uid=%lu gid=%lu\n", (unsigned long)uid, (unsigned long)gid); close(fd); return 0; }
        if (strstr(buf, "ERROR")) { printf("AT_ERROR uid=%lu gid=%lu\n", (unsigned long)uid, (unsigned long)gid); close(fd); return 5; }
        if (used >= sizeof(buf) - 1) { fprintf(stderr, "response too long\n"); close(fd); return 1; }
    }
}
