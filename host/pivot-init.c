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
    if (n > 0) write(2, buf, (size_t)n < sizeof buf ? (size_t)n : sizeof buf - 1);
}

static int bind_one(const char *src, const char *dst, int rec) {
    mkdir(dst, 0755);
    if (mount(src, dst, NULL, MS_BIND | (rec ? MS_REC : 0), NULL) < 0) {
        msg("bind failed: ", dst);
        return -1;
    }
    return 0;
}

static int mount_apex_one(const char *name) {
    char img[256], dev[64], dst[256];
    int cfd = -1, lfd = -1, ifd = -1, num = -1;
    int attached = 0;
    struct loop_info64 info;

    snprintf(img, sizeof img, "/data/local/apeximg/%s.img", name);
    snprintf(dst, sizeof dst, "/system/apex/%s", name);
    if (access(img, R_OK) != 0 || access(dst, F_OK) != 0) {
        msg("APEX path missing: ", name);
        return -1;
    }
    cfd = open("/dev/loop-control", O_RDWR);
    if (cfd >= 0) { num = ioctl(cfd, LOOP_CTL_GET_FREE); close(cfd); }
    if (num < 0) return -1;
    snprintf(dev, sizeof dev, "/dev/block/loop%d", num);
    lfd = open(dev, O_RDWR);
    if (lfd < 0) {
        snprintf(dev, sizeof dev, "/dev/loop%d", num);
        lfd = open(dev, O_RDWR);
    }
    if (lfd < 0) goto fail;
    ifd = open(img, O_RDONLY);
    if (ifd < 0) goto fail;
    if (ioctl(lfd, LOOP_SET_FD, ifd) < 0) goto fail;
    attached = 1;
    memset(&info, 0, sizeof info);
    info.lo_flags = LO_FLAGS_READ_ONLY | LO_FLAGS_AUTOCLEAR;
    if (ioctl(lfd, LOOP_SET_STATUS64, &info) < 0) goto fail;
    if (mount(dev, dst, "ext4", MS_RDONLY | MS_NOATIME | MS_NOSUID | MS_NODEV,
              "noload") < 0) goto fail;
    close(ifd);
    close(lfd);
    msg("APEX loop mounted: ", name);
    return 0;

fail:
    msg("APEX loop failed: ", name);
    if (lfd >= 0) {
        if (attached) ioctl(lfd, LOOP_CLR_FD, 0);
        close(lfd);
    }
    if (ifd >= 0) close(ifd);
    return -1;
}

static int mount_apex_images(void) {
    static const char *names[] = {
        "com.android.tzdata", "com.android.adservices",
        "com.android.appsearch", "com.android.extservices",
        "com.android.ipsec", "com.android.media.swcodec",
        "com.android.mediaprovider", "com.android.neuralnetworks",
        "com.android.ondevicepersonalization", "com.android.os.statsd",
        "com.android.scheduling", "com.android.sdkext", "com.android.uwb",
        NULL
    };
    int ok = 0;
    for (int i = 0; names[i]; i++)
        if (mount_apex_one(names[i]) == 0) ok++;
    return ok;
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
    if (lfd < 0) { msg("no loop device", NULL); goto fail; }

    ifd = open(img, O_RDWR);
    if (ifd < 0) { msg("image open failed", NULL); goto fail; }
    if (ioctl(lfd, LOOP_SET_FD, ifd) < 0) {
        msg("LOOP_SET_FD failed: ", strerror(errno));
        close(ifd);
        goto fail;
    }
    close(ifd);

    if (mount(dev, mp, "ext4", MS_NOATIME, NULL) < 0) {
        msg("ext4 mount failed", NULL);
        ioctl(lfd, LOOP_CLR_FD, 0);
        goto fail;
    }
    /* Release loop devices automatically when this mount namespace exits. */
    struct loop_info64 root_info;
    memset(&root_info, 0, sizeof root_info);
    root_info.lo_flags = LO_FLAGS_AUTOCLEAR;
    if (ioctl(lfd, LOOP_SET_STATUS64, &root_info) < 0) {
        msg("root loop autoclear failed: ", strerror(errno));
        umount2(mp, MNT_DETACH);
        ioctl(lfd, LOOP_CLR_FD, 0);
        goto fail;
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
        if (bind_one(src, dst, 1) < 0) goto fail;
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

    if (mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL) < 0 ||
        mount(NULL, mp, NULL, MS_PRIVATE, NULL) < 0) goto fail;

    snprintf(dst, sizeof dst, "%s/.oldroot", mp);
    mkdir(dst, 0755);
    if (syscall(SYS_pivot_root, mp, dst) != 0) {
        msg("pivot_root failed: ", strerror(errno));
        goto fail;
    }
    if (chdir("/") != 0 || umount2("/.oldroot", MNT_DETACH) < 0) goto fail;
    rmdir("/.oldroot");
    msg("root switched", NULL);

    /* apexd binds these sources into /apex before zygote starts. */
    const char *locked = getenv("G98_REQUIRE_RO");
    if (!locked || strcmp(locked, "0") != 0) {
        if (mount_apex_images() != 13) {
            msg("APEX set incomplete", NULL);
            goto fail;
        }
        sync();
        if (mount(NULL, "/", NULL, MS_REMOUNT | MS_RDONLY | MS_NOATIME, NULL) < 0) {
            msg("root remount ro failed: ", strerror(errno));
            goto fail;
        }
        msg("root read-only, APEX loops ready", NULL);
    }

    argv[0] = (char *)"/system/bin/init";
    execv("/system/bin/init", argv);
    msg("exec init failed: ", strerror(errno));

fail:
    if (lfd >= 0) close(lfd);
    return 127;
}
