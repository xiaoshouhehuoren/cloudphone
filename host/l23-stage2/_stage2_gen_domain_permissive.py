import socket,paramiko,sys,re,os,hashlib
sys.stdout.reconfigure(encoding="utf-8",errors="replace")
s=socket.socket();s.settimeout(10)
try:s.bind(("192.168.5.115",0))
except Exception:pass
s.connect(("192.168.5.111",22))
c=paramiko.SSHClient();c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect("192.168.5.111",username="root",password=os.environ["G98_SSH_PASSWORD"],sock=s,timeout=10,allow_agent=False,look_for_keys=False)
files=["/system/etc/selinux/plat_sepolicy.cil","/system/etc/selinux/mapping/33.0.cil","/vendor/etc/selinux/plat_pub_versioned.cil","/vendor/etc/selinux/vendor_sepolicy.cil"]
texts=[];sf=c.open_sftp();os.makedirs("tmp/continue_20261211/l23/cil-domain-permissive",exist_ok=True)
for p in files:
 n=p.split("/")[-1]
 _,o,e=c.exec_command("docker exec wx5 /system/bin/cat "+p,timeout=45)
 data=o.read().decode("utf-8","replace");err=e.read().decode("utf-8","replace")
 if o.channel.recv_exit_status()!=0:raise RuntimeError(p+": "+err)
 local="tmp/continue_20261211/l23/cil-domain-permissive/"+n
 open(local,"w",encoding="utf-8",newline="\n").write(data);texts.append(data)
 print("SOURCE",p,len(data),hashlib.sha256(data.encode()).hexdigest())
domains=set();already=set();declared=set()
for txt in texts:
 for m in re.finditer(r"\(typeattributeset\s+domain\s+\(([^)]*)\)\)",txt,re.S):domains.update(m.group(1).split())
 for m in re.finditer(r"\(typepermissive\s+(\S+)\)",txt):already.add(m.group(1))
 for m in re.finditer(r"\((?:type|typealias)\s+(\S+)\)",txt):declared.add(m.group(1))
missing=sorted(domains-declared)
todo=sorted((domains&declared)-already)
print("UNDECLARED_DOMAIN_ENTRIES",len(missing),missing)
if not todo:raise RuntimeError("no declared domain types found")
out="; Generated from original CIL: all process domains permissive, no allow rules added.\n"+"".join("(typepermissive %s)\n"%x for x in todo)
local="tmp/continue_20261211/l23/domain_permissive.cil"
open(local,"w",encoding="utf-8",newline="\n").write(out)
print("DOMAIN_TYPES",len(domains),"ALREADY_PERMISSIVE",sorted(already),"NEW_RULES",len(todo),"BYTES",len(out),"SHA256",hashlib.sha256(out.encode()).hexdigest())
print("HAS_KERNEL", "kernel" in todo, "kernel_33_0" in todo, "HAS_UNTRUSTED", "untrusted_app" in todo, "untrusted_app_33_0" in todo)
with sf.open("/tmp/domain_permissive.cil","w") as f:f.write(out)
sf.close()
cmd="/system/bin/secilc /system/etc/selinux/plat_sepolicy.cil -m -M true -G -N -c 33 /system/etc/selinux/mapping/33.0.cil -o /data/local/tmp/sepolicy.domain_permissive -f /sys/fs/selinux/null /vendor/etc/selinux/plat_pub_versioned.cil /vendor/etc/selinux/vendor_sepolicy.cil /data/local/tmp/domain_permissive.cil"
full="docker cp /tmp/domain_permissive.cil wx5:/data/local/tmp/domain_permissive.cil >/dev/null && docker exec wx5 /system/bin/sh -c '"+cmd+"; rc=$?; echo RC=$rc; if [ $rc -eq 0 ]; then wc -c /data/local/tmp/sepolicy.domain_permissive; sha256sum /data/local/tmp/sepolicy.domain_permissive; fi' && docker cp wx5:/data/local/tmp/sepolicy.domain_permissive /root/backup/l23_wx5_20261211/sepolicy.domain_permissive >/dev/null && sha256sum /root/backup/l23_wx5_20261211/sepolicy.domain_permissive"
_,o,e=c.exec_command(full,timeout=180);out=o.read().decode("utf-8","replace");err=e.read().decode("utf-8","replace");rc=o.channel.recv_exit_status();print(out);print(err if err.strip() else "");c.close();sys.exit(rc)
