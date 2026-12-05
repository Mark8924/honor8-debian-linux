#!/usr/bin/python3
"""Future reviewed root route lease. Default PLAN never reads a device."""
from pathlib import Path
import argparse,fcntl,json,os,re,signal,socket,stat,sys,tempfile,time
from profile import *

ROOT=Path('/run/frd-desktop-audio')
UNIT='frd-desktop-audio.service'
STOP=False

def write_state(value):
    fd,tmp=tempfile.mkstemp(prefix='.STATE-',dir=ROOT)
    try:
        os.fchmod(fd,0o600)
        with os.fdopen(fd,'wb') as f:f.write(encoded(value));f.flush();os.fsync(f.fileno())
        os.replace(tmp,ROOT/'STATE.json');d=os.open(ROOT,os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
        try:os.fsync(d)
        finally:os.close(d)
    finally:
        if os.path.lexists(tmp):os.unlink(tmp)

def notify(value):
    path=os.environ.get('NOTIFY_SOCKET');need(path and path[0] in ('/','@'),'owned systemd notification endpoint')
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as s:s.sendto(value.encode(),('\0'+path[1:]) if path.startswith('@') else path)

def stop_signal(*args):
    global STOP
    STOP=True

def main():
    p=argparse.ArgumentParser(allow_abbrev=False);p.add_argument('action',choices=('preflight','render','run','cleanup'));p.add_argument('--execute',action='store_true');p.add_argument('--spec');p.add_argument('--spec-sha256');p.add_argument('--output');a=p.parse_args()
    if not a.execute:print(json.dumps(dict(status='PLAN_ONLY',action=a.action,phone_operations=0,device_opens=0,service_operations=0)));return
    from linux_backend import LinuxBackend,Controls,trusted,command
    need(re.fullmatch('[0-9a-f]{64}',a.spec_sha256 or ''),'explicit actual prerequisite SHA')
    raw=Path(a.spec).read_bytes() if a.action=='render' else trusted(a.spec)
    need(len(raw)<=1048576 and sha(raw)==a.spec_sha256,'explicit prerequisite bytes');spec=json.loads(raw)
    if a.action=='render':
        # Data-only preparation; never install to /etc or infer card identity.
        out=Path(a.output);need(out.is_absolute() and not os.path.lexists(out),'exclusive absolute render directory');out.mkdir(mode=0o700)
        for name,body in render(spec['card'],startup_policy(spec)).items():
            with (out/name).open('xb') as f:f.write(body)
        print(json.dumps(dict(status='PROFILE_DATA_RENDERED_NOT_INSTALLED',files=list(render(spec['card'],startup_policy(spec))),runtime_acceptance=False)));return
    need(os.geteuid()==0 and sys.flags.no_site and sys.dont_write_bytecode and not sys.flags.optimize,'fresh root python3 -E -S -B required')
    if a.action=='preflight':
        backend=LinuxBackend(spec,lambda *args:None)
        try:backend.preflight();print('PREREQUISITES_OBSERVED_NO_PCM_OPEN_OR_SERVICE_START')
        finally:
            if backend.ctl:backend.ctl.finish()
        return
    need(ROOT.is_dir() and not ROOT.is_symlink(),'systemd-owned runtime directory required');s=ROOT.stat();need(s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o700,'root0700 audio journal');os.umask(0o077)
    owner=command(['/usr/bin/systemctl','show',UNIT,'--no-pager','-p','MainPID,InvocationID,ExecMainStartTimestampMonotonic,ActiveState,KillMode,Restart']).stdout.decode();owner=dict(l.split('=',1) for l in owner.splitlines() if '=' in l)
    invocation=os.environ.get('INVOCATION_ID');need(re.fullmatch('[0-9a-f]{32}',invocation or '') and owner.get('InvocationID')==invocation and owner.get('KillMode')==('mixed' if startup_policy(spec)=='desktop' else 'control-group') and owner.get('Restart')=='no','exact current owned root audio unit')
    lock=os.open(ROOT/'CONTROL.lock',os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR|os.O_CLOEXEC,0o600);fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    state={'schema':'frd-desktop-audio-owned-lease-v3','boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'invocation_id':invocation,'spec_sha256':a.spec_sha256,'before_route':None,'mutated':False,'start_initial':None,'owners':{},'events':[],'runtime_accepted':False}
    def journal(step,value):
        if step=='INTENT':state.update(before_route=value['before_route'],mutated=True)
        elif step=='START-INTENT':state['start_initial']=value
        elif step=='OWNED-UNITS':state['owners']=value
        state['events']=(state['events']+[dict(step=step,monotonic_ns=time.monotonic_ns(),value=value)])[-12:];write_state(state)
    backend=LinuxBackend(spec,journal);lease=Lease(backend,journal)
    try:
        if a.action=='cleanup':
            if not (ROOT/'STATE.json').exists():print('NO_OWNED_ROUTE_INTENT_NO_MUTATIONS');return
            previous=json.loads(trusted(ROOT/'STATE.json'));need(previous['schema']==state['schema'] and previous['boot_id']==state['boot_id'] and previous['invocation_id']==invocation and previous['spec_sha256']==a.spec_sha256,'exact same root-unit/boot/spec journal')
            state.update(previous)
            if state['events'] and state['events'][-1]['step']=='CLEANUP' and state['events'][-1]['value']['errors']==[]:print('OWNED_CLEANUP_ALREADY_COMPLETED');return
            # Cleanup does not depend on the session bus/Shell/environment or
            # daemon health, which may already be gone. No raw PA fallback.
            need(spec['state']=='ACTUAL_BRIDGE_V6_AND_AUDIO_UNITS_REVIEWED' and (os.uname().release,os.uname().version)==(spec['kernel']['release'],spec['kernel']['version']),'same actual bridge kernel for cleanup')
            card=card_valid(spec['card']);need(Path('/proc/asound/card'+str(card['index'])+'/id').read_text().strip()==card['id'],'same cleanup card')
            library=spec['alsa_library'];need(sha(trusted(library['path']))==library['sha256'],'same reviewed control library');backend.ctl=Controls(library['path'],card['index'])
            backend.start_initial=state['start_initial'];backend.owned=state['owners'];lease.before=state['before_route'];lease.mutated=state['mutated'];lease.owners=state['owners'];result=lease.cleanup();need(not result['errors'],'independent owned audio cleanup errors');return
        need(owner.get('MainPID')==str(os.getpid()) and owner.get('ActiveState') in ('active','activating'),'root route controller must be actual unit MainPID')
        for sig in (signal.SIGTERM,signal.SIGINT,signal.SIGHUP):signal.signal(sig,stop_signal)
        primary=None
        try:
            lease.start();notify('READY=1\nSTATUS=Checked speaker route armed; desktop volume is controlled by PipeWire')
            while not STOP:
                lease.observe();notify('WATCHDOG=1');time.sleep(1)
        except DesktopSessionEnded as ended:journal('SESSION-ENDED',dict(reason=str(ended),automatic_rearm=False))
        except BaseException as error:primary=error;journal('FAILURE',dict(error_type=type(error).__name__,error=str(error)[:2048],automatic_rearm=False))
        finally:
            result=lease.cleanup()
            if result['errors'] and primary is None:primary=RuntimeError('owned audio cleanup errors')
        if primary:raise primary
    finally:
        if backend.ctl:backend.ctl.finish()
        os.close(lock)

if __name__=='__main__':main()
