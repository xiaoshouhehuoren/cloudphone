#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/bpf.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

/*
 * g98-tcp-keepalive: attach a minimal cgroup/sock_ops BPF program to a
 * container's cgroup v2 directory so every outbound TCP connection automatically
 * enables SO_KEEPALIVE with short idle/interval timers.
 *
 * Why: WeChat Mars longlink sockets do not set SO_KEEPALIVE and send their
 * first application-level heartbeat at 210s. Upstream NAT / CGNAT gateways
 * often silently drop idle TCP mappings in <180s, causing 100% periodic
 * "disconnect reason noop timeout" drops. Host-side cgroup sock_ops refreshes
 * NAT mappings every ~30s with zero container/app footprint.
 */

static int bpf_sys(enum bpf_cmd cmd, union bpf_attr *attr, unsigned int size) {
    return (int)syscall(__NR_bpf, cmd, attr, size);
}

#define BPF_ALU64_IMM(OP, DST, IMM)     ((struct bpf_insn){ .code = BPF_ALU64 | BPF_OP(OP) | BPF_K, .dst_reg = DST, .src_reg = 0, .off = 0, .imm = IMM })
#define BPF_MOV64_REG(DST, SRC)     ((struct bpf_insn){ .code = BPF_ALU64 | BPF_MOV | BPF_X, .dst_reg = DST, .src_reg = SRC, .off = 0, .imm = 0 })
#define BPF_MOV64_IMM(DST, IMM)     ((struct bpf_insn){ .code = BPF_ALU64 | BPF_MOV | BPF_K, .dst_reg = DST, .src_reg = 0, .off = 0, .imm = IMM })
#define BPF_LDX_MEM(SIZE, DST, SRC, OFF)     ((struct bpf_insn){ .code = BPF_LDX | BPF_SIZE(SIZE) | BPF_MEM, .dst_reg = DST, .src_reg = SRC, .off = OFF, .imm = 0 })
#define BPF_ST_MEM(SIZE, DST, OFF, IMM)     ((struct bpf_insn){ .code = BPF_ST | BPF_SIZE(SIZE) | BPF_MEM, .dst_reg = DST, .src_reg = 0, .off = OFF, .imm = IMM })
#define BPF_JMP_IMM(OP, DST, IMM, OFF)     ((struct bpf_insn){ .code = BPF_JMP | BPF_OP(OP) | BPF_K, .dst_reg = DST, .src_reg = 0, .off = OFF, .imm = IMM })
#define BPF_EMIT_CALL(FUNC)     ((struct bpf_insn){ .code = BPF_JMP | BPF_CALL, .dst_reg = 0, .src_reg = 0, .off = 0, .imm = FUNC })
#define BPF_EXIT_INSN()     ((struct bpf_insn){ .code = BPF_JMP | BPF_EXIT, .dst_reg = 0, .src_reg = 0, .off = 0, .imm = 0 })

static int load_keepalive_prog(int idle_s, int intvl_s, int cnt) {
    struct bpf_insn prog[] = {
        /* 0: save struct bpf_sock_ops *skops in r6 */
        BPF_MOV64_REG(BPF_REG_6, BPF_REG_1),
        /* 1: r0 = skops->op (offset 0) */
        BPF_LDX_MEM(BPF_W, BPF_REG_0, BPF_REG_6, 0),
        /* 2: if (r0 != BPF_SOCK_OPS_ACTIVE_ESTABLISHED_CB) goto done (insn 35, delta = 32) */
        BPF_JMP_IMM(BPF_JNE, BPF_REG_0, BPF_SOCK_OPS_ACTIVE_ESTABLISHED_CB, 32),

        /* 3..10: bpf_setsockopt(skops, SOL_SOCKET, SO_KEEPALIVE, &1, 4) */
        BPF_ST_MEM(BPF_W, BPF_REG_10, -4, 1),
        BPF_MOV64_REG(BPF_REG_1, BPF_REG_6),
        BPF_MOV64_IMM(BPF_REG_2, SOL_SOCKET),
        BPF_MOV64_IMM(BPF_REG_3, SO_KEEPALIVE),
        BPF_MOV64_REG(BPF_REG_4, BPF_REG_10),
        BPF_ALU64_IMM(BPF_ADD, BPF_REG_4, -4),
        BPF_MOV64_IMM(BPF_REG_5, 4),
        BPF_EMIT_CALL(BPF_FUNC_setsockopt),

        /* 11..18: bpf_setsockopt(skops, IPPROTO_TCP, TCP_KEEPIDLE, &idle_s, 4) */
        BPF_ST_MEM(BPF_W, BPF_REG_10, -4, idle_s),
        BPF_MOV64_REG(BPF_REG_1, BPF_REG_6),
        BPF_MOV64_IMM(BPF_REG_2, IPPROTO_TCP),
        BPF_MOV64_IMM(BPF_REG_3, TCP_KEEPIDLE),
        BPF_MOV64_REG(BPF_REG_4, BPF_REG_10),
        BPF_ALU64_IMM(BPF_ADD, BPF_REG_4, -4),
        BPF_MOV64_IMM(BPF_REG_5, 4),
        BPF_EMIT_CALL(BPF_FUNC_setsockopt),

        /* 19..26: bpf_setsockopt(skops, IPPROTO_TCP, TCP_KEEPINTVL, &intvl_s, 4) */
        BPF_ST_MEM(BPF_W, BPF_REG_10, -4, intvl_s),
        BPF_MOV64_REG(BPF_REG_1, BPF_REG_6),
        BPF_MOV64_IMM(BPF_REG_2, IPPROTO_TCP),
        BPF_MOV64_IMM(BPF_REG_3, TCP_KEEPINTVL),
        BPF_MOV64_REG(BPF_REG_4, BPF_REG_10),
        BPF_ALU64_IMM(BPF_ADD, BPF_REG_4, -4),
        BPF_MOV64_IMM(BPF_REG_5, 4),
        BPF_EMIT_CALL(BPF_FUNC_setsockopt),

        /* 27..34: bpf_setsockopt(skops, IPPROTO_TCP, TCP_KEEPCNT, &cnt, 4) */
        BPF_ST_MEM(BPF_W, BPF_REG_10, -4, cnt),
        BPF_MOV64_REG(BPF_REG_1, BPF_REG_6),
        BPF_MOV64_IMM(BPF_REG_2, IPPROTO_TCP),
        BPF_MOV64_IMM(BPF_REG_3, TCP_KEEPCNT),
        BPF_MOV64_REG(BPF_REG_4, BPF_REG_10),
        BPF_ALU64_IMM(BPF_ADD, BPF_REG_4, -4),
        BPF_MOV64_IMM(BPF_REG_5, 4),
        BPF_EMIT_CALL(BPF_FUNC_setsockopt),

        /* 35..36: done: return 1 */
        BPF_MOV64_IMM(BPF_REG_0, 1),
        BPF_EXIT_INSN(),
    };

    char log_buf[16384];
    memset(log_buf, 0, sizeof(log_buf));
    union bpf_attr attr;
    memset(&attr, 0, sizeof(attr));
    attr.prog_type = BPF_PROG_TYPE_SOCK_OPS;
    attr.expected_attach_type = BPF_CGROUP_SOCK_OPS;
    attr.insn_cnt = sizeof(prog) / sizeof(prog[0]);
    attr.insns = (uintptr_t)prog;
    attr.license = (uintptr_t)"GPL";
    attr.log_level = 1;
    attr.log_size = sizeof(log_buf);
    attr.log_buf = (uintptr_t)log_buf;
    strncpy(attr.prog_name, "g98_keepalive", sizeof(attr.prog_name) - 1);

    int fd = bpf_sys(BPF_PROG_LOAD, &attr, sizeof(attr));
    if (fd < 0) {
        fprintf(stderr, "BPF_PROG_LOAD failed: %s\n%s\n", strerror(errno), log_buf);
    }
    return fd;
}

static int is_already_attached(int cg_fd, const char *want_name) {
    uint32_t prog_ids[32];
    union bpf_attr q;
    memset(&q, 0, sizeof(q));
    q.query.target_fd = cg_fd;
    q.query.attach_type = BPF_CGROUP_SOCK_OPS;
    q.query.prog_ids = (uintptr_t)prog_ids;
    q.query.prog_cnt = 32;
    if (bpf_sys(BPF_PROG_QUERY, &q, sizeof(q)) < 0) return 0;
    for (uint32_t i = 0; i < q.query.prog_cnt && i < 32; i++) {
        union bpf_attr g;
        memset(&g, 0, sizeof(g));
        g.prog_id = prog_ids[i];
        int pfd = bpf_sys(BPF_PROG_GET_FD_BY_ID, &g, sizeof(g));
        if (pfd < 0) continue;
        struct bpf_prog_info info;
        memset(&info, 0, sizeof(info));
        union bpf_attr inf;
        memset(&inf, 0, sizeof(inf));
        inf.info.bpf_fd = pfd;
        inf.info.info_len = sizeof(info);
        inf.info.info = (uintptr_t)&info;
        int match = 0;
        if (bpf_sys(BPF_OBJ_GET_INFO_BY_FD, &inf, sizeof(inf)) == 0) {
            if (strcmp(info.name, want_name) == 0) match = 1;
        }
        close(pfd);
        if (match) return 1;
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s <cgroup_path> [idle_s=30] [intvl_s=15] [cnt=4]\n", argv[0]);
        return 2;
    }
    const char *cg_path = argv[1];
    int idle_s = argc > 2 ? atoi(argv[2]) : 30;
    int intvl_s = argc > 3 ? atoi(argv[3]) : 15;
    int cnt = argc > 4 ? atoi(argv[4]) : 4;
    if (idle_s < 5) idle_s = 5;
    if (intvl_s < 5) intvl_s = 5;
    if (cnt < 2) cnt = 2;

    int cg_fd = open(cg_path, O_RDONLY | O_DIRECTORY);
    if (cg_fd < 0) {
        fprintf(stderr, "open(%s) failed: %s\n", cg_path, strerror(errno));
        return 1;
    }
    if (is_already_attached(cg_fd, "g98_keepalive")) {
        printf("already_attached %s\n", cg_path);
        close(cg_fd);
        return 0;
    }
    int prog_fd = load_keepalive_prog(idle_s, intvl_s, cnt);
    if (prog_fd < 0) {
        close(cg_fd);
        return 1;
    }
    union bpf_attr att;
    memset(&att, 0, sizeof(att));
    att.target_fd = cg_fd;
    att.attach_bpf_fd = prog_fd;
    att.attach_type = BPF_CGROUP_SOCK_OPS;
    att.attach_flags = BPF_F_ALLOW_MULTI;
    if (bpf_sys(BPF_PROG_ATTACH, &att, sizeof(att)) < 0) {
        fprintf(stderr, "BPF_PROG_ATTACH(%s) failed: %s\n", cg_path, strerror(errno));
        close(prog_fd);
        close(cg_fd);
        return 1;
    }
    printf("attached %s idle=%d intvl=%d cnt=%d\n", cg_path, idle_s, intvl_s, cnt);
    close(prog_fd);
    close(cg_fd);
    return 0;
}
