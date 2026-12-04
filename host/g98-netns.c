// g98-netns <phy|link> <id> <target_pid>
//   g98-netns phy  <wiphy_index> <pid>  把整个 phy（含全部 vif）搬进目标 netns  (NL80211_CMD_SET_WIPHY_NETNS)
//   g98-netns link <ifname>      <pid>  只把单个 netdev 搬进目标 netns          (RTM_NEWLINK + IFLA_NET_NS_FD)
// 为什么要自己写：iw 只按名字在 /sys/class/ieee80211 里查 phy，容器里那个 /sys 是宿主 sysfs 视图，
// 已被 pin 进容器 netns 的 phy 在上面根本看不到，于是 iw 一律 ENOENT；iproute2 的
// "ip link set <无线接口> netns" 又会因无线设备被当成 "netns is immutable" 拒绝。
// 走 generic netlink / rtnetlink 直接给序号就能绕开这两层。
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/socket.h>
#include <net/if.h>
#include <linux/netlink.h>
#include <linux/rtnetlink.h>
#include <linux/genetlink.h>
#include <linux/nl80211.h>

#define CTRL_ATTR_FAMILY_ID 1
#define CTRL_CMD_GETFAMILY 3
#ifndef NLA_OK
#define NLA_OK(nla, len) ((len) >= (int)sizeof(struct nlattr) && \
                          (nla)->nla_len >= sizeof(struct nlattr) && (nla)->nla_len <= (len))
#endif
#ifndef NLA_NEXT
#define NLA_NEXT(nla, attrlen) ((attrlen) -= NLA_ALIGN((nla)->nla_len), \
                                (struct nlattr *)(((char *)(nla)) + NLA_ALIGN((nla)->nla_len)))
#endif

static int open_ns(unsigned pid) {
  char p[64];
  snprintf(p, sizeof(p), "/proc/%u/ns/net", pid);
  int fd = open(p, O_RDONLY);
  if (fd < 0) perror(p);
  return fd;
}

static int genl_family(int fd, const char *name) {
  static unsigned char buf[512];
  memset(buf, 0, sizeof(buf));
  struct nlmsghdr *nh = (struct nlmsghdr *)buf;
  nh->nlmsg_len = NLMSG_LENGTH(GENL_HDRLEN);
  nh->nlmsg_type = GENL_ID_CTRL;
  nh->nlmsg_flags = NLM_F_REQUEST;
  nh->nlmsg_seq = 1;
  struct genlmsghdr *gh = (struct genlmsghdr *)NLMSG_DATA(nh);
  gh->cmd = CTRL_CMD_GETFAMILY;
  gh->version = 1;
  struct nlattr *na = (struct nlattr *)((char *)gh + GENL_HDRLEN);
  na->nla_type = CTRL_ATTR_FAMILY_NAME;
  na->nla_len = NLA_HDRLEN + strlen(name) + 1;
  memcpy((char *)na + NLA_HDRLEN, name, strlen(name) + 1);
  nh->nlmsg_len = NLMSG_LENGTH(GENL_HDRLEN + NLA_ALIGN(na->nla_len));
  if (send(fd, nh, nh->nlmsg_len, 0) < 0) { perror("send"); return -1; }
  static char rbuf[8192];
  int n = recv(fd, rbuf, sizeof(rbuf), 0);
  if (n < 0) { perror("recv"); return -1; }
  for (struct nlmsghdr *r = (struct nlmsghdr *)rbuf; NLMSG_OK(r, (unsigned)n); r = NLMSG_NEXT(r, n)) {
    if (r->nlmsg_type == NLMSG_ERROR) {
      struct nlmsgerr *e = (struct nlmsgerr *)NLMSG_DATA(r);
      fprintf(stderr, "family lookup: %s\n", strerror(-e->error));
      return -1;
    }
    struct genlmsghdr *g = (struct genlmsghdr *)NLMSG_DATA(r);
    int len = (int)(r->nlmsg_len - NLMSG_LENGTH(GENL_HDRLEN));
    for (struct nlattr *a = (struct nlattr *)((char *)g + GENL_HDRLEN); NLA_OK(a, len); a = NLA_NEXT(a, len)) {
      if (a->nla_type == CTRL_ATTR_FAMILY_ID) {
        unsigned short id;
        memcpy(&id, (char *)a + NLA_HDRLEN, sizeof(id));
        return (int)id;
      }
    }
  }
  return -1;
}

static int do_phy(unsigned idx, int nsfd) {
  int fd = socket(AF_NETLINK, SOCK_RAW, NETLINK_GENERIC);
  if (fd < 0) { perror("socket"); return 1; }
  struct sockaddr_nl sa;
  memset(&sa, 0, sizeof(sa));
  sa.nl_family = AF_NETLINK;
  if (bind(fd, (struct sockaddr *)&sa, sizeof(sa)) < 0) { perror("bind"); return 1; }
  int fam = genl_family(fd, "nl80211");
  if (fam < 0) { fprintf(stderr, "no nl80211\n"); return 1; }

  static char buf[512];
  memset(buf, 0, sizeof(buf));
  struct nlmsghdr *nh = (struct nlmsghdr *)buf;
  nh->nlmsg_type = (unsigned short)fam;
  nh->nlmsg_flags = NLM_F_REQUEST | NLM_F_ACK;
  nh->nlmsg_seq = 2;
  struct genlmsghdr *gh = (struct genlmsghdr *)NLMSG_DATA(nh);
  gh->cmd = NL80211_CMD_SET_WIPHY_NETNS;
  gh->version = 1;
  int off = 0;
  struct nlattr *na = (struct nlattr *)((char *)gh + GENL_HDRLEN + off);
  na->nla_type = NL80211_ATTR_WIPHY;
  na->nla_len = NLA_HDRLEN + 4;
  memcpy((char *)na + NLA_HDRLEN, &idx, 4);
  off += NLA_ALIGN(na->nla_len);
  int fdarg = nsfd;
  na = (struct nlattr *)((char *)gh + GENL_HDRLEN + off);
  na->nla_type = NL80211_ATTR_NETNS_FD;
  na->nla_len = NLA_HDRLEN + 4;
  memcpy((char *)na + NLA_HDRLEN, &fdarg, 4);
  off += NLA_ALIGN(na->nla_len);
  nh->nlmsg_len = NLMSG_LENGTH(GENL_HDRLEN + off);
  if (send(fd, nh, nh->nlmsg_len, 0) < 0) { perror("send"); return 1; }
  static char rbuf[4096];
  int n = recv(fd, rbuf, sizeof(rbuf), 0);
  for (struct nlmsghdr *r = (struct nlmsghdr *)rbuf; n > 0 && NLMSG_OK(r, (unsigned)n); r = NLMSG_NEXT(r, n)) {
    if (r->nlmsg_type == NLMSG_ERROR) {
      struct nlmsgerr *e = (struct nlmsgerr *)NLMSG_DATA(r);
      if (e->error == 0) { printf("ok: phy %u moved\n", idx); return 0; }
      fprintf(stderr, "phy move failed: %s (%d)\n", strerror(-e->error), -e->error);
      return 1;
    }
  }
  return 1;
}

static int do_link(const char *ifname, int nsfd) {
  unsigned ifi = if_nametoindex(ifname);
  if (!ifi) { fprintf(stderr, "%s: %s\n", ifname, strerror(errno)); return 1; }
  int fd = socket(AF_NETLINK, SOCK_RAW, NETLINK_ROUTE);
  if (fd < 0) { perror("socket"); return 1; }
  static char buf[512];
  memset(buf, 0, sizeof(buf));
  struct nlmsghdr *nh = (struct nlmsghdr *)buf;
  nh->nlmsg_len = NLMSG_LENGTH(sizeof(struct ifinfomsg));
  nh->nlmsg_type = RTM_NEWLINK;
  nh->nlmsg_flags = NLM_F_REQUEST | NLM_F_ACK;
  nh->nlmsg_seq = 3;
  struct ifinfomsg *ifi_msg = (struct ifinfomsg *)NLMSG_DATA(nh);
  ifi_msg->ifi_family = AF_UNSPEC;
  ifi_msg->ifi_index = (int)ifi;
  struct nlattr *na = (struct nlattr *)((char *)ifi_msg + NLMSG_ALIGN(sizeof(struct ifinfomsg)));
  na->nla_type = IFLA_NET_NS_FD;
  na->nla_len = NLA_HDRLEN + 4;
  memcpy((char *)na + NLA_HDRLEN, &nsfd, 4);
  nh->nlmsg_len = NLMSG_LENGTH(NLMSG_ALIGN(sizeof(struct ifinfomsg)) + NLA_ALIGN(na->nla_len));
  if (send(fd, nh, nh->nlmsg_len, 0) < 0) { perror("send"); return 1; }
  static char rbuf[4096];
  int n = recv(fd, rbuf, sizeof(rbuf), 0);
  for (struct nlmsghdr *r = (struct nlmsghdr *)rbuf; n > 0 && NLMSG_OK(r, (unsigned)n); r = NLMSG_NEXT(r, n)) {
    if (r->nlmsg_type == NLMSG_ERROR) {
      struct nlmsgerr *e = (struct nlmsgerr *)NLMSG_DATA(r);
      if (e->error == 0) { printf("ok: %s moved\n", ifname); return 0; }
      fprintf(stderr, "link move failed: %s (%d)\n", strerror(-e->error), -e->error);
      return 1;
    }
  }
  return 1;
}

int main(int argc, char **argv) {
  if (argc != 4) {
    fprintf(stderr, "usage: %s phy <wiphy_index> <pid>\n       %s link <ifname> <pid>\n", argv[0], argv[0]);
    return 2;
  }
  int nsfd = open_ns((unsigned)strtoul(argv[3], NULL, 10));
  if (nsfd < 0) return 1;
  if (!strcmp(argv[1], "phy")) return do_phy((unsigned)strtoul(argv[2], NULL, 10), nsfd);
  if (!strcmp(argv[1], "link")) return do_link(argv[2], nsfd);
  fprintf(stderr, "unknown mode %s\n", argv[1]);
  return 2;
}
