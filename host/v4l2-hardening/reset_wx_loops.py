#!/usr/bin/env python3
import fcntl,json,os,re,stat,subprocess,sys,time
args=sys.argv[1:]
C=args[0] if args else ''
if not re.fullmatch(r'wx[1-5]',C):raise SystemExit('usage: reset_wx_loops.py [wxN] [--dry-run]')
DRY='--dry-run' in args[1:]
if len(args)>2 or (len(args)==2 and not DRY):raise SystemExit('bad arguments')
IMG='/srv/rootfs/'+C+'/rootfs.ext4'
EXPECTED=['com.android.tzdata','com.android.adservices','com.android.appsearch','com.android.extservices','com.android.ipsec','com.android.media.swcodec','com.android.mediaprovider','com.android.neuralnetworks','com.android.ondevicepersonalization','com.android.os.statsd','com.android.scheduling','com.android.sdkext','com.android.uwb']
def gone(exc):return isinstance(exc,(FileNotFoundError,ProcessLookupError))
def kernel_thread(pid):
 try:
  with open('/proc/'+pid+'/status') as f:lines=f.readlines()
 except OSError as e:
  if gone(e):return None
  raise
 return any(line.strip()=='Kthread: 1' for line in lines) or any(line.startswith('State:') and line.split()[1]=='Z' for line in lines)
def loop_entries():
 out={}
 for line in subprocess.check_output(['losetup','-a'],text=True).splitlines():
  m=re.match(r'/dev/loop([0-9]+):\s+\[([0-9]+)\]:([0-9]+)\s+\((.*)\)$',line)
  if not m:raise SystemExit('unparsed losetup line: '+line)
  out[int(m.group(1))]={'backing':m.group(4),'key':m.group(2)+':'+m.group(3)}
 return out
def references():
 mountrefs=set();fdrefs=set()
 for p in os.listdir('/proc'):
  if not p.isdigit():continue
  kthread=kernel_thread(p)
  if kthread is None or kthread:continue
  try:
   with open('/proc/'+p+'/mountinfo') as f:
    for line in f:
     parts=line.split()
     if len(parts)>2 and parts[2].startswith('7:'):mountrefs.add(int(parts[2].split(':')[1]))
  except OSError as e:
   if gone(e):continue
   if getattr(e,'errno',None)==22 and kernel_thread(p):continue
   raise
  try:fds=os.listdir('/proc/'+p+'/fd')
  except OSError as e:
   if gone(e):continue
   raise
  for fd in fds:
   try:s=os.stat('/proc/'+p+'/fd/'+fd)
   except OSError as e:
    if gone(e):continue
    raise
   if stat.S_ISBLK(s.st_mode) and os.major(s.st_rdev)==7:fdrefs.add(os.minor(s.st_rdev))
 return mountrefs,fdrefs
def collect(target):
 entries=loop_entries();mountrefs,fdrefs=references();roots=sorted(n for n,e in entries.items() if e['backing']=='/')
 plans=[];active=[]
 for idx,n in enumerate(roots):
  if entries[n]['key']!=target:continue
  end=roots[idx+1] if idx+1<len(roots) else max(entries)+1
  nums=list(range(n,end));present=[x for x in nums if x in entries]
  if len(present)<1 or len(present)>14 or present!=list(range(n,n+len(present))):raise SystemExit('unexpected '+C+' generation layout '+str(nums)+' present='+str(present))
  for off,x in enumerate(present[1:],1):
   b=entries[x]['backing'];suffix='/'+EXPECTED[off-1]+'.img'
   if not (b.startswith('/local/apeximg/') or b.startswith('/data/local/apeximg/')) or not b.endswith(suffix):raise SystemExit('unexpected '+C+' generation backing '+str(x)+' '+b)
  refs=[x for x in present if x in mountrefs or x in fdrefs]
  item={'root':n,'loops':present,'refs':refs}
  (active if refs else plans).append(item)
 return {'entries':entries,'plans':plans,'active':active}
def flat(plans):return sorted((x for p in plans for x in p['loops']),reverse=True)
def ensure_stopped():
 r=subprocess.run(['docker','inspect','-f','{{.State.Running}}',C],text=True,capture_output=True)
 value=r.stdout.strip()
 if r.returncode==0:
  if value=='false':return
  if value=='true':raise SystemExit(C+' still running')
  raise SystemExit('unexpected docker inspect output for '+C+': '+value)
 diagnostic=(r.stdout+r.stderr).lower()
 if ('no such container' in diagnostic or 'no such object' in diagnostic) and C.lower() in diagnostic:return
 raise SystemExit('cannot confirm '+C+' stopped: '+r.stderr.strip())
def ensure_protected(snap,protected,allowed):
 entries=snap['entries']
 for n,identity in protected.items():
  if entries.get(n)!=identity:raise SystemExit('protected loop changed/reused: '+str(n))
 for n in entries:
  if n not in protected and n not in allowed:raise SystemExit('unexpected new loop during transaction: '+str(n))
lst=os.lstat(IMG)
if not stat.S_ISREG(lst.st_mode):raise SystemExit('rootfs is not a regular file')
st=os.stat(IMG)
if (st.st_dev,st.st_ino)!=(lst.st_dev,lst.st_ino):raise SystemExit('rootfs changed during identity check')
target=str(st.st_dev)+':'+str(st.st_ino)
lockPath='/run/g98-wx-lifecycle.lock'
inherited=os.environ.get('G98_WX_LIFECYCLE_LOCK_FD')
if inherited is not None:
 try:lockFd=int(inherited)
 except ValueError:raise SystemExit('invalid inherited lifecycle lock fd')
 if lockFd<0 or os.fstat(lockFd).st_ino!=os.stat(lockPath).st_ino or os.fstat(lockFd).st_dev!=os.stat(lockPath).st_dev:raise SystemExit('inherited fd is not the lifecycle lock')
 fcntl.flock(lockFd,fcntl.LOCK_EX|fcntl.LOCK_NB);lock=None
else:
 lockFd=None;lock=open(lockPath,'a+');os.chmod(lockPath,0o600)
 deadline=time.monotonic()+300
 while True:
  try:
   fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
  except BlockingIOError:
   if time.monotonic()>=deadline:raise SystemExit('timeout acquiring g98 wx lifecycle lock')
   time.sleep(0.2)
first=collect(target);selected=flat(first['plans']);initial=first['entries']
protected={n:e for n,e in initial.items() if n not in selected}
print(C.upper()+'_LOOP_PLAN '+json.dumps({'target':target,'dryRun':DRY,'detach':first['plans'],'active':first['active'],'protectedLoops':len(protected)}),flush=True)
if DRY:sys.exit(0)
ensure_stopped()
if first['active']:raise SystemExit('refusing to detach referenced '+C+' generation')
for n in selected:
 ensure_stopped()
 now=collect(target)
 if now['active']:raise SystemExit('new referenced '+C+' generation before detach')
 current=flat(now['plans'])
 if n not in current or now['entries'].get(n)!=initial[n]:raise SystemExit('target loop identity changed before detach: '+str(n))
 ensure_protected(now,protected,set(current))
 r=subprocess.run(['losetup','-d','/dev/loop'+str(n)],text=True,capture_output=True)
 if r.returncode:raise SystemExit('losetup detach failed loop'+str(n)+': '+r.stderr)
 if n in loop_entries():raise SystemExit('loop still attached or immediately reused '+str(n))
last=collect(target);ensure_protected(last,protected,set())
for n in selected:
 if n in last['entries']:raise SystemExit('detached loop returned/reused '+str(n))
end=os.stat(IMG)
if (end.st_dev,end.st_ino)!=(st.st_dev,st.st_ino):raise SystemExit('rootfs identity changed during transaction')
print(C.upper()+'_STALE_LOOPS_DETACHED '+str(len(selected)),flush=True)
