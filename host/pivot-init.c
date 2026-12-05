#define _GNU_SOURCE
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <linux/loop.h>

static void msg(const char *a, const char *b) {
    char buf[256];
    int n = snprintf(buf, sizeof buf, "PIVOT: %s%s\n", a, b ? b : "");
    if (n > 0) write(2, buf, (size_t)n);
}

static int bind_one(const char *src, const char *dst, int rec) {
    mkdir(dst, 0755);
    if (mount(src, dst, NULL, MS_BIND | (rec ? MS_REC : 0), NULL) < 0) {
        msg("bind failed: ", dst);
        return -1;
    }
    return 0;
}

int main(int argc, char **argv) {
    const char *img = access("/root.img", R_OK) == 0 ? "/root.img" : "/data/rootfs.ext4";
    const char *mp  = "/rootfs";
    char dev[64], dst[128];
    int lfd = -1, ifd = -1, num = -1;
    const char *dirs[]  = { "proc", "sys", "dev", "data", NULL };
    const char *files[] = { "resolv.conf", "hostname", "hosts", NULL };

    (void)argc;
    mkdir(mp, 0755);

    int cfd = open("/dev/loop-control", O_RDWR);
    if (cfd >= 0) { num = ioctl(cfd, LOOP_CTL_GET_FREE); close(cfd); }
    if (num >= 0) {
        snprintf(dev, sizeof dev, "/dev/block/loop%d", num);
        lfd = open(dev, O_RDWR);
        if (lfd < 0) {
            snprintf(dev, sizeof dev, "/dev/loop%d", num);
            lfd = open(dev, O_RDWR);
        }
    }
    if (lfd < 0) { msg("no loop device", NULL); goto fallback; }

    ifd = open(img, O_RDWR);
    if (ifd < 0) { msg("image open failed", NULL); goto fallback; }
    if (ioctl(lfd, LOOP_SET_FD, ifd) < 0) msg("LOOP_SET_FD failed", NULL);
    close(ifd);

    if (mount(dev, mp, "ext4", MS_NOATIME, NULL) < 0) {
        msg("ext4 mount failed", NULL);
        goto fallback;
    }
    /* Drop the loop/backing fds right away: they point at a block device and
       would otherwise be inherited by init -> zygote -> system_server, where
       the zygote fork checks fds and aborts on st_mode == BLOCK. */
    close(lfd);
    lfd = -1;
    msg("root image mounted on ", dev);
    msg("image = ", img);

    for (int i = 0; dirs[i]; i++) {
        snprintf(dst, sizeof dst, "%s/%s", mp, dirs[i]);
        char src[64];
        snprintf(src, sizeof src, "/%s", dirs[i]);
        bind_one(src, dst, 1);
    }
    for (int i = 0; files[i]; i++) {
        char src[64];
        snprintf(dst, sizeof dst, "%s/etc/%s", mp, files[i]);
        snprintf(src, sizeof src, "/etc/%s", files[i]);
        if (access(src, R_OK) == 0 && access(dst, F_OK) != 0) {
            /* copy content instead of bind-mounting: a bind would keep the docker
               overlay source path visible in /proc/self/mountinfo */
            char buf[4096];
            int in = open(src, O_RDONLY), out;
            ssize_t n;
            if (in < 0) continue;
            out = open(dst, O_CREAT | O_TRUNC | O_WRONLY, 0644);
            if (out < 0) { close(in); continue; }
            while ((n = read(in, buf, sizeof buf)) > 0) {
                if (write(out, buf, (size_t)n) != n) break;
            }
            close(in);
            close(out);
        }
    }

    mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL);
    mount(NULL, mp, NULL, MS_PRIVATE, NULL);

    snprintf(dst, sizeof dst, "%s/.oldroot", mp);
    mkdir(dst, 0755);
    if (syscall(SYS_pivot_root, mp, dst) != 0) {
        msg("pivot_root failed: ", strerror(errno));
        goto fallback;
    }
    if (chdir("/") != 0) msg("chdir failed", NULL);
    umount2("/.oldroot", MNT_DETACH);
    rmdir("/.oldroot");
    msg("root switched", NULL);

    argv[0] = (char *)"/system/bin/init";
    execv("/system/bin/init", argv);
    msg("exec init failed: ", strerror(errno));

fallback:
    argv[0] = (char *)"/init";
    execv("/init", argv);
    msg("fallback exec failed: ", strerror(errno));
    return 127;
}
