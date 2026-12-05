"""Future explicit target backend. No import-time hardware/service actions."""
from pathlib import Path
import ctypes as C,errno,gzip,json,math,os,re,selectors,signal,stat,subprocess,time
from profile import *

START_GATE=Path('/run/frd-audio-active-owner')

class HelperDeadline(RuntimeError):
    pass

OWNER_KEYS=('MainPID','InvocationID','ExecMainStartTimestampMonotonic')
ALL_UNITS=SERVICES+SOCKETS
COMPETING_UNITS=('pipewire-media-session.service','pulseaudio.service','pulseaudio.socket')
UNIT_BIN={'pipewire.service':'/usr/bin/pipewire','pipewire-pulse.service':'/usr/bin/pipewire-pulse','wireplumber.service':'/usr/bin/wireplumber'}
PROFILE_DEST={'90-frd-speaker-playback-v3.conf':'/etc/alsa/conf.d/90-frd-speaker-playback-v3.conf',
 '99-zz-frd-playback-default-v1.conf':'/etc/alsa/conf.d/99-zz-frd-playback-default-v1.conf',
 '80-frd-speaker-spa-v1.conf':'/etc/pipewire/pipewire.conf.d/80-frd-speaker-spa-v1.conf',
 '80-frd-speaker-no-acp-v1.conf':'/etc/wireplumber/wireplumber.conf.d/80-frd-speaker-no-acp-v1.conf'}

def trusted(path,limit=16*1048576):
    path=Path(path);need(path.is_absolute() and path.resolve(strict=True)==path,'canonical root-pinned path')
    for p in (path.parent,*path.parent.parents):
        s=p.lstat();need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022,'root-controlled ancestry')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        s=os.fstat(fd);need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o022 and s.st_size<=limit,'bounded trusted file')
        with os.fdopen(os.dup(fd),'rb') as f:data=f.read(limit+1)
        key=lambda v:(v.st_dev,v.st_ino,v.st_size,v.st_mtime_ns,v.st_ctime_ns)
        need(len(data)==s.st_size and key(s)==key(os.fstat(fd))==key(path.lstat()),'trusted file identity changed');return data
    finally:os.close(fd)

def command(argv,timeout=3,limit=1048576,check=True):
    # Anonymous memory-backed output avoids pipe back-pressure across the
    # root controller/user-manager boundary. Sizes and elapsed time remain
    # bounded, and no device data is sent to a network service.
    import tempfile
    with tempfile.TemporaryFile(dir='/run' if Path('/run').is_dir() else None) as out, tempfile.TemporaryFile(dir='/run' if Path('/run').is_dir() else None) as err:
        process=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=out,stderr=err,start_new_session=True,env={'PATH':'/usr/bin:/bin','LC_ALL':'C'});end=time.monotonic()+timeout;done=False
        try:
            while process.poll() is None:
                if time.monotonic()>=end:raise HelperDeadline('bounded audio helper deadline')
                need(os.fstat(out.fileno()).st_size<=limit and os.fstat(err.fileno()).st_size<=65536,'bounded audio helper output')
                time.sleep(.01)
            need(os.fstat(out.fileno()).st_size<=limit and os.fstat(err.fileno()).st_size<=65536,'bounded audio helper output')
            out.seek(0);err.seek(0);result=subprocess.CompletedProcess(argv,process.returncode,out.read(limit+1),err.read(65537));done=True
        finally:
            if not done:
                try:os.killpg(process.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                process.wait(timeout=1)
    if check:need(result.returncode==0,'audio helper failed: '+result.stderr[-1024:].decode(errors='replace'))
    return result

def user(*args):
    protocol=bool(args and args[0] in ('/usr/bin/pw-dump','/usr/bin/wpctl'))
    bus='unix:path=/run/user/1000/systemd/private' if args and args[0]=='/usr/bin/systemctl' else 'unix:path=/run/user/1000/bus'
    prefix=['/usr/bin/setpriv','--reuid=1000','--regid=1000','--init-groups','/usr/bin/env','-i','PATH=/usr/bin:/bin','HOME=/home/frd','USER=frd','LOGNAME=frd','XDG_RUNTIME_DIR=/run/user/1000','DBUS_SESSION_BUS_ADDRESS='+bus]
    if protocol:
        # Metadata tools do not produce audio or need realtime threads. Keep
        # them as bounded children of this root lease rather than spawning a
        # second user service and waiting for its D-Bus lifecycle.
        return prefix+['PIPEWIRE_PROPS={ module.rt = false }',*args]
    return prefix+list(args)

def exec_identity(text):
    # systemd appends runtime timestamps/PID/status to ExecStart. Those are
    # observations, not executable configuration, and change on every start.
    need(isinstance(text,str) and len(text)<=8192 and text.count('{')==text.count('}')==1,'one bounded ExecStart command')
    pairs=re.findall(r'(?:^\{|;)\s*(path|argv\[\]|ignore_errors)=([^;{}]+)',text.strip())
    value={k:v.strip() for k,v in pairs}
    need(len(pairs)==3 and set(value)=={'path','argv[]','ignore_errors'},'complete single ExecStart static identity')
    return value

def muted_node_props(rows):
    # Adapter exports both software mixer Props and ALSA device Props.
    # Only the mixer object carries mute; two different Props objects are valid.
    mixers=[v for v in rows if isinstance(v,dict) and 'mute' in v]
    return len(mixers)==1 and mixers[0]['mute'] is True

def user_policy_ready(rows,pid):
    clients=[v for v in rows if v.get('type')=='PipeWire:Interface:Client'
             and str(v.get('info',{}).get('props',{}).get('pipewire.sec.pid'))==str(pid)
             and v.get('info',{}).get('props',{}).get('wireplumber.daemon') is True
             and v.get('info',{}).get('props',{}).get('wireplumber.export-core') is not True]
    if len(clients)!=1:return False
    client=clients[0];props=client['info']['props']
    features=set(re.findall(r'[a-z][a-z0-9_.-]*',str(props.get('session.services',''))))
    if not {'audio','policy.default-nodes','policy.linking.standard'}<=features:return False
    sinks={v.get('info',{}).get('props',{}).get('node.name') for v in rows
           if v.get('type')=='PipeWire:Interface:Node' and v.get('info',{}).get('props',{}).get('media.class')=='Audio/Sink'}
    metadata=[v for v in rows if v.get('type')=='PipeWire:Interface:Metadata'
              and v.get('props',{}).get('metadata.name')=='default'
              and v.get('props',{}).get('client.id')==client['id']]
    for meta in metadata:
        for row in meta.get('metadata',[]):
            if row.get('key')=='default.audio.sink' and isinstance(row.get('value'),dict) and row['value'].get('name') in sinks:return True
    return False

def saved_speaker_props():
    path=Path('/home/frd/.local/state/wireplumber/stream-properties')
    if not os.path.lexists(path):return None
    for parent in (path.parent,*path.parent.parents):
        st=parent.lstat();need(stat.S_ISDIR(st.st_mode) and not parent.is_symlink(),'ordinary state-directory ancestry')
    fd=os.open(path,os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_uid==1000 and st.st_size<=1048576,'bounded ordinary user state file')
        with os.fdopen(os.dup(fd),'rb') as f:raw=f.read(1048577)
        need(len(raw)<=1048576,'bounded ordinary user state')
    finally:os.close(fd)
    prefix='Audio/Sink:node.name:'+NODE+'='
    lines=[line[len(prefix):] for line in raw.decode().splitlines() if line.startswith(prefix)]
    need(len(lines)<=1,'unique speaker state entry')
    if not lines:return None
    row=json.loads(lines[0]);need(isinstance(row,dict),'ordinary speaker state object');return row

def restored_props_match(actual,saved):
    if saved is None:return True
    if 'mute' in saved and (type(saved['mute']) is not bool or actual.get('mute') is not saved['mute']):return False
    if 'volume' in saved:
        if type(saved['volume']) not in (int,float) or type(actual.get('volume')) not in (int,float) or not math.isfinite(actual['volume']) or not math.isfinite(saved['volume']) or abs(actual['volume']-saved['volume'])>1e-6:return False
    if 'channelVolumes' in saved:
        x,y=actual.get('channelVolumes'),saved['channelVolumes']
        if not isinstance(x,list) or not isinstance(y,list) or len(x)!=len(y):return False
        if not all(type(a) in (int,float) and type(b) in (int,float) and math.isfinite(a) and math.isfinite(b) and abs(a-b)<=1e-6 for a,b in zip(x,y)):return False
    if 'channelMap' in saved and actual.get('channelMap')!=saved['channelMap']:return False
    return True

class Controls:
    """Typed ALSA control metadata (no PCM opens and no raw PA interface)."""
    def __init__(self,library,card):
        self.lib=C.CDLL(library);self.card=card;self.handle=C.c_void_p()
        def bind(name,args,ret=C.c_int):
            fn=getattr(self.lib,name);fn.argtypes=args;fn.restype=ret;return fn
        ptr=C.c_void_p;u=C.c_uint;i=C.c_int;long=C.c_long;string=C.c_char_p
        self.open=bind('snd_ctl_open',[C.POINTER(ptr),string,i]);self.close=bind('snd_ctl_close',[ptr]);self.info=bind('snd_ctl_elem_info',[ptr,ptr]);self.value_read=bind('snd_ctl_elem_read',[ptr,ptr])
        for kind in ('info','value','id'):
            bind('snd_ctl_elem_'+kind+'_malloc',[C.POINTER(ptr)]);bind('snd_ctl_elem_'+kind+'_free',[ptr],None)
        bind('snd_ctl_elem_info_set_name',[ptr,string],None);bind('snd_ctl_elem_info_set_interface',[ptr,i],None);bind('snd_ctl_elem_info_get_id',[ptr,ptr],None);bind('snd_ctl_elem_value_set_id',[ptr,ptr],None)
        for name in ('type','count'):bind('snd_ctl_elem_info_get_'+name,[ptr],u)
        for name in ('min','max','step'):bind('snd_ctl_elem_info_get_'+name,[ptr],long)
        for name in ('user','readable','writable','tlv_readable'):bind('snd_ctl_elem_info_is_'+name,[ptr],i)
        bind('snd_ctl_elem_value_get_integer',[ptr,u],long);bind('snd_ctl_elem_value_get_boolean',[ptr,u],i);bind('snd_ctl_elem_tlv_read',[ptr,ptr,C.POINTER(u),u])
        bind('snd_ctl_card_info_malloc',[C.POINTER(ptr)]);bind('snd_ctl_card_info_free',[ptr],None);bind('snd_ctl_card_info',[ptr,ptr]);bind('snd_ctl_card_info_get_card',[ptr],i)
        bind('snd_ctl_card_info_get_id',[ptr],string);bind('snd_ctl_card_info_get_name',[ptr],string)
        need(self.open(C.byref(self.handle),('hw:'+str(card)).encode(),0)==0,'open exact ALSA card control')
    def card_identity(self):
        info=C.c_void_p();L=self.lib;need(L.snd_ctl_card_info_malloc(C.byref(info))==0,'card-info allocation')
        try:
            need(L.snd_ctl_card_info(self.handle,info)==0,'actual ALSA card info')
            return dict(index=int(L.snd_ctl_card_info_get_card(info)),id=L.snd_ctl_card_info_get_id(info).decode(),name=L.snd_ctl_card_info_get_name(info).decode())
        finally:L.snd_ctl_card_info_free(info)
    def get(self,name):
        info=C.c_void_p();ident=C.c_void_p();value=C.c_void_p();L=self.lib
        for kind,p in (('info',info),('id',ident),('value',value)):need(getattr(L,'snd_ctl_elem_'+kind+'_malloc')(C.byref(p))==0,'ALSA control metadata allocation')
        try:
            L.snd_ctl_elem_info_set_interface(info,2);L.snd_ctl_elem_info_set_name(info,name.encode());rc=self.info(self.handle,info)
            if rc==-errno.ENOENT:return None
            need(rc==0,'exact control information unavailable: '+name)
            row={n:int(getattr(L,'snd_ctl_elem_info_get_'+n)(info)) for n in ('type','count')}
            need(row['count'] in (1,2),'bounded named-control value count')
            # ALSA's min/max/step accessors accept INTEGER, not BOOLEAN.
            if row['type']==2:row.update({n:int(getattr(L,'snd_ctl_elem_info_get_'+n)(info)) for n in ('min','max','step')})
            row.update({n:bool(getattr(L,'snd_ctl_elem_info_is_'+n)(info)) for n in ('user','readable','writable','tlv_readable')})
            L.snd_ctl_elem_info_get_id(info,ident);L.snd_ctl_elem_value_set_id(value,ident)
            if row['type'] in (1,2):
                need(self.value_read(self.handle,value)==0,'control read');getter=L.snd_ctl_elem_value_get_boolean if row['type']==1 else L.snd_ctl_elem_value_get_integer;row['values']=[int(getter(value,j)) for j in range(row['count'])]
            if row['tlv_readable']:
                tlv=(C.c_uint*4)();need(L.snd_ctl_elem_tlv_read(self.handle,ident,tlv,16)==0,'bounded exact volume TLV');row['tlv']=list(tlv)
            return row
        finally:
            for kind,p in (('value',value),('id',ident),('info',info)):getattr(L,'snd_ctl_elem_'+kind+'_free')(p)
    def finish(self):
        if self.handle:self.close(self.handle);self.handle=C.c_void_p()

    def resolved_config(self,card):
        """Inspect the effective ALSA tree without opening any PCM."""
        L=self.lib;ptr=C.c_void_p
        for name,args,ret in (('snd_config_update_ref',[C.POINTER(ptr)],C.c_int),('snd_config_unref',[ptr],None),('snd_config_search',[ptr,C.c_char_p,C.POINTER(ptr)],C.c_int),('snd_config_get_string',[ptr,C.POINTER(C.c_char_p)],C.c_int),('snd_config_get_integer',[ptr,C.POINTER(C.c_long)],C.c_int),('snd_config_get_ireal',[ptr,C.POINTER(C.c_double)],C.c_int)):
            fn=getattr(L,name);fn.argtypes=args;fn.restype=ret
        root=ptr();need(L.snd_config_update_ref(C.byref(root))==0,'actual effective ALSA configuration')
        def value(path,kind=str):
            node=ptr();rc=L.snd_config_search(root,path.encode(),C.byref(node))
            if rc==-errno.ENOENT:return None
            need(rc==0,'effective ALSA config lookup')
            output=C.c_char_p() if kind is str else C.c_long() if kind is int else C.c_double();fn=L.snd_config_get_string if kind is str else L.snd_config_get_integer if kind is int else L.snd_config_get_ireal
            need(fn(node,C.byref(output))==0,'effective ALSA config field type: '+path);return output.value.decode() if kind is str else output.value
        def absent(path):
            node=ptr();need(L.snd_config_search(root,path.encode(),C.byref(node))==-errno.ENOENT,'forbidden ALSA fallback/capture field: '+path)
        try:
            expected={'pcm.default.type':'asym','pcm.default.playback.pcm.type':'pipewire','pcm.default.playback.pcm.playback_node':NODE,'ctl.default.type':'pipewire',
             'pcm.'+PCM+'.type':'asym','pcm.'+PCM+'.playback.pcm.type':'hw','pcm.'+PCM+'.playback.pcm.card':card['id']}
            need(all(value(p)==v for p,v in expected.items()),'resolved default→PipeWire and named playback-only asym→hw chain')
            base='pcm.'+PCM+'.playback.pcm.'
            need(value(base+'device',int)==0 and value(base+'subdevice',int)==0,'effective exact hardware playback endpoint')
            for suffix in ('slave','control','min_dB','max_dB','resolution','fallback'):absent(base+suffix)
            for path in ('pcm.default.capture','pcm.default.playback.pcm.fallback','ctl.default.fallback','pcm.'+PCM+'.capture'):absent(path)
            return expected
        finally:L.snd_config_unref(root)

class LinuxBackend:
    def __init__(self,spec,journal):self.spec=spec;self.journal=journal;self.ctl=None;self.owned={};self.start_initial=None;self.snapshot=None;self.next_static=0.;self.next_routes=0.
    def unit(self,name):
        need(name in ALL_UNITS+COMPETING_UNITS,'scoped standard audio unit')
        raw=command(user('/usr/bin/systemctl','--user','show',name,'--no-pager','-p','Id,LoadState,ActiveState,SubState,MainPID,ControlPID,ControlGroup,Slice,InvocationID,ExecMainStartTimestampMonotonic,FragmentPath,DropInPaths,ExecStart,UnitFileState,Restart,KillMode'),check=False).stdout.decode();row=dict(l.split('=',1) for l in raw.splitlines() if '=' in l)
        need(row.get('Id')==name,'literal audio unit');return row
    @staticmethod
    def drained(row):return row.get('ActiveState') in ('inactive','failed') and row.get('MainPID','0')=='0' and row.get('ControlPID','0')=='0'
    def cgroup_mount(self):
        rows=[]
        for line in Path('/proc/self/mountinfo').read_text().splitlines():
            left,right=line.split(' - ',1);fields=left.split();tail=right.split()
            if tail[0]=='cgroup2' or (tail[0]=='cgroup' and 'name=systemd' in tail[2].split(',')):
                need(fields[3]=='/' and '\\' not in fields[4],'full canonical systemd cgroup mount');rows.append(Path(fields[4]))
        need(len(rows)==1 and rows[0].is_absolute() and rows[0].resolve(strict=True)==rows[0],'one actual systemd cgroup mount');return rows[0]
    def cgroup_quiet(self,name,row,owner=None):
        if name not in SERVICES:return True
        # Stock reviewed services have Slice=session.slice. Keep the actual
        # manager cgroup as an explicit prerequisite so a cleared inactive
        # unit ControlGroup cannot hide an old surviving descendant.
        base=self.spec['user_manager']['ControlGroup'];need(isinstance(base,str) and base.startswith('/') and base.endswith('/user@1000.service') and all(p not in ('','.','..') for p in base.split('/')[1:]),'actual user-manager cgroup path')
        expected=base+'/session.slice/'+name
        need(row.get('ControlGroup','') in ('',expected) and (not owner or owner.get('ControlGroup','') in ('',expected)),'same exact reviewed service cgroup')
        pending=[self.cgroup_mount()/expected.lstrip('/')];seen=0
        while pending:
            path=pending.pop();seen+=1;need(seen<=128,'bounded owned audio cgroup hierarchy')
            if not path.exists():continue
            need(path.is_dir() and not path.is_symlink(),'actual service cgroup directory')
            try:
                with (path/'cgroup.procs').open('rb') as stream:raw=stream.read(65537)
                need(len(raw)<=65536 and all(v.isdigit() for v in raw.split()),'bounded actual cgroup task list')
                if raw.strip():return False
                for child in path.iterdir():
                    if child.is_dir():
                        need(seen+len(pending)<128,'bounded owned audio cgroup hierarchy');pending.append(child)
            except FileNotFoundError:
                need(not path.exists(),'cgroup disappeared during bounded drain read')
        return True
    def jobs(self):
        raw=command(user('/usr/bin/systemctl','--user','list-jobs','--plain','--full','--no-legend','--no-pager'),limit=65536).stdout.decode();rows=[]
        for line in raw.splitlines():
            if not line.strip():continue
            parts=line.split();need(len(parts)==4 and parts[0].isdigit(),'literal bounded systemd job row')
            if parts[1] in ALL_UNITS+COMPETING_UNITS:rows.append(dict(id=parts[0],unit=parts[1],type=parts[2],state=parts[3]))
        return rows
    def no_competing_audio(self):
        # Stock pipewire-pulse Wants the legacy media-session unit. Its ALSA
        # probes would not obey WirePlumber's exact-card rule. Never mask or
        # stop it here: reviewed migration must first prove absent/masked.
        for n in COMPETING_UNITS:
            row=self.unit(n);need(row.get('LoadState') in ('not-found','masked') and self.drained(row),'competing audio server/session manager must be absent or already masked: '+n)
    def desktop_session(self):
        if startup_policy(self.spec)!='desktop':return
        session=self.spec.get('desktop_session',{})
        need(set(session)=={'guardian','shell'},'actual owned desktop session required')
        for role,name in (('guardian','frd-native-standard15.service'),('shell','org.gnome.Shell@wayland.service')):
            expected=session[role]
            argv=['/usr/bin/systemctl',*(['--user'] if role=='shell' else []),'show',name,'--no-pager','-p','MainPID,InvocationID,ExecMainStartTimestampMonotonic,ActiveState,Result']
            row=dict(l.split('=',1) for l in command(user(*argv) if role=='shell' else argv).stdout.decode().splitlines() if '=' in l)
            need(row.get('InvocationID')==expected['InvocationID'],'foreign desktop replacement')
            if row.get('ActiveState') in ('deactivating','inactive') and row.get('Result')=='success':
                raise DesktopSessionEnded(role+' ended normally')
            need(row.get('ActiveState')=='active' and all(row.get(k)==expected[k] for k in OWNER_KEYS),'owned desktop failed or changed')
    def immutable(self):
        self.desktop_session()
        spec=self.spec;need(spec.get('schema')=='frd-explicit-spa-speaker-actual-prerequisites-v1' and spec.get('state')=='ACTUAL_BRIDGE_V6_AND_AUDIO_UNITS_REVIEWED','DRAFT/unbuilt/unreviewed prerequisites refused')
        boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip();need(boot==spec['boot_id'],'same explicit actual boot')
        k=spec['kernel'];need((os.uname().release,os.uname().version)==(k['release'],k['version']) and os.uname().release!='4.4.23-frd19','current kernel19 has no accepted bridge-v6; no fallback')
        need(sha(gzip.decompress(Path('/proc/config.gz').read_bytes()))==k['config_sha256'] and sha(Path('/sys/kernel/notes').read_bytes())==k['notes_sha256'],'actual coherent future kernel tuple/config/notes')
        receipt=spec['bridge_runtime_receipt'];raw=trusted(receipt['path']);need(sha(raw)==receipt['sha256'],'actual reviewed bridge-runtime receipt')
        proof=json.loads(raw);need(proof.get('schema')=='frd-audio-bridge-v6-actual-runtime-v1' and proof.get('state')=='ACTUAL_KERNEL_AND_CHANGED_MODULES_VERIFIED' and proof.get('boot_id')==boot and proof.get('kernel')==k and proof.get('bridge_source_manifest_sha256')==BRIDGE_SOURCE and proof.get('all_struct_snd_soc_pcm_runtime_consumers_coherent') is True,'real coherent bridge-v6 kernel/module proof required, not source acceptance')
        for name,row in proof['loaded_modules'].items():
            need(re.fullmatch('[A-Za-z0-9_]+',name) and sha(trusted(row['path'],64*1048576))==row['sha256'] and sha((Path('/sys/module')/name/'notes/.note.gnu.build-id').read_bytes())==row['live_notes_sha256'],'actual complete changed-module file/live build-id')
        migration=spec['audio_activation_receipt'];raw=trusted(migration['path']);need(sha(raw)==migration['sha256'],'explicit actual whole-audio environment migration receipt')
        migration=json.loads(raw);need(migration.get('schema')=='frd-desktop-audio-activation-cohort-v1' and migration.get('state')=='ACTUAL_AUDIO_ENV_BASELINE_AND_CACHE_REBOUND' and migration.get('boot_id')==boot and migration.get('source_manifest_sha256') not in (None,'7b5dc0d0bd8253def1c4284454268c16e20f0bc2dba23426b8a8a31a72a2b7d5') and migration.get('camera_quarantine_unchanged') is True and migration.get('helper_effective_units_reverified') is True and migration.get('loader_cache_revalidated') is True,'source51 stays frozen; reviewed new audio-aware framework/baseline/cache cohort required')
        need(sha(trusted(migration['binding_path']))==migration['binding_sha256'] and sha(trusted(migration['source_manifest_path']))==migration['source_manifest_sha256'],'actual new framework binding/source receipt join')
        need(migration.get('clean_manager_new_bus_verified') is True,'new clean activation bus required; manager/Shell unsets cannot clear an old D-Bus activation environment')
        manager=dict(l.split('=',1) for l in command(['/usr/bin/systemctl','show','user@1000.service','--no-pager','-p','MainPID,InvocationID,ExecMainStartTimestampMonotonic,ControlGroup,ActiveState']).stdout.decode().splitlines() if '=' in l)
        need(manager.get('ActiveState')=='active' and {key:manager.get(key) for key in (*OWNER_KEYS,'ControlGroup')}==spec['user_manager'],'same actual user-manager owner and cgroup')
        bus=dict(l.split('=',1) for l in command(user('/usr/bin/systemctl','--user','show','dbus.service','--no-pager','-p','MainPID,InvocationID,ExecMainStartTimestampMonotonic,ActiveState')).stdout.decode().splitlines() if '=' in l)
        need(bus.get('ActiveState')=='active' and {k:bus[k] for k in OWNER_KEYS}==migration['activation_bus']['owner'],'same actual clean activation bus owner')
        pid=int(bus['MainPID']);need(Path('/proc',str(pid),'stat').read_text().rsplit(')',1)[1].split()[19]==str(migration['activation_bus']['starttime']),'same clean activation bus birth')
        bus_env=dict(v.split('=',1) for v in Path('/proc',str(pid),'environ').read_bytes().decode().split('\0') if '=' in v);need(all(not bus_env.get(k) for k in ('PULSE_SERVER','PIPEWIRE_REMOTE','CANBERRA_DRIVER')),'activation bus inherited legacy audio suppression')
        got=command(['/usr/bin/dpkg-query','-W','-f=${binary:Package}\t${Version}\n',*VERSIONS]).stdout.decode();versions=dict(l.split('\t',1) for l in got.splitlines());need(versions==VERSIONS,'exact reviewed old userspace package cohort')
        for path,pin in spec['pinned_files'].items():need(sha(trusted(path,64*1048576))==pin,'reviewed file changed: '+path)
        card=card_valid(spec['card']);base=Path('/proc/asound/card'+str(card['index']));need((base/'id').read_text().strip()==card['id'] and str((Path('/sys/class/sound/card'+str(card['index']))/'device').resolve(strict=True))==card['sysfs_device'],'same actual onboard card index/id/device, no guessed platform name')
        for name,body in render(card,startup_policy(spec)).items():need(trusted(PROFILE_DEST[name])==body,'actual installed explicit profile differs from rendered exact-card data')
        camera=spec['camera_quarantine'];raw=trusted(camera['path']);need(sha(raw)==camera['sha256'] and b'monitor.v4l2 = disabled' in raw and b'monitor.libcamera = disabled' in raw,'retain exact camera quarantine')
        for path in spec['required_absent_user_configs']:need(not os.path.lexists(path),'unreviewed user audio configuration override')
        # The installer/reviewer supplies the complete actual conf search
        # inventory, including distribution and system directories; no file
        # with an unreviewed monitor/PCM override may be added later.
        for path,names in spec['configuration_directories'].items():need(sorted(p.name for p in Path(path).iterdir())==names,'audio config search inventory changed')
        # Names alone do not bind a distribution config symlink's target.
        links={str(p):os.readlink(p) for directory in spec['configuration_directories'] for p in Path(directory).iterdir() if p.is_symlink()}
        need(links==spec.get('configuration_symlinks'),'audio config logical symlink targets changed')
        env=json.loads(command(user('/usr/bin/systemctl','--user','--output=json','show-environment')).stdout)
        overrides=('ALSA_CONFIG_PATH','ALSA_CONFIG_DIR','ALSA_PLUGIN_DIR','SPA_PLUGIN_DIR','PIPEWIRE_CONFIG_DIR','PIPEWIRE_CONFIG_PREFIX','WIREPLUMBER_CONFIG_DIR','WIREPLUMBER_DATA_DIR','WIREPLUMBER_MODULE_DIR','PIPEWIRE_NODE','PIPEWIRE_ALSA')
        need(all(not env.get(k) and not os.environ.get(k) for k in overrides),'unreviewed ALSA/SPA/PipeWire configuration override')
        need(all(not env.get(k) for k in ('PULSE_SERVER','PIPEWIRE_REMOTE','CANBERRA_DRIVER')),'desktop audio suppression must be removed in a separate reviewed activation cohort')
        # Audio belongs to the clean user manager/bus, not a graphics process.
        # Migration already proves the old cohort was stopped and a new clean
        # bus created. Requiring a live Shell here creates a startup cycle:
        # ordinary clients can activate audio before the route owns the PA.
        for name in ALL_UNITS:
            row=self.unit(name);expected=spec['reviewed_units'][name];keys=('FragmentPath','DropInPaths')
            need(row['LoadState']=='loaded' and not row.get('UnitFileState','').startswith('masked') and all(row.get(k)==expected[k] for k in keys),'quarantined/unreviewed effective audio unit; controller never unmasks: '+name)
            need(Path(row['FragmentPath']).resolve(strict=True)!=Path('/dev/null'),'masked audio unit')
            if name in UNIT_BIN:
                identity=exec_identity(row.get('ExecStart'));need(identity==exec_identity(expected['ExecStart']),'reviewed executable/argv changed')
                need(identity=={'path':UNIT_BIN[name],'argv[]':UNIT_BIN[name],'ignore_errors':'no'},'actual unwrapped standard package executable required')
            if name in SERVICES:need(row.get('Restart')=='no' and row.get('KillMode')=='control-group' and row.get('Slice')=='session.slice','reviewed audio lifecycle has no automatic daemon restart and drains its exact session cgroup')
        gate_dropin=b'[Unit]\nConditionPathExists=/run/frd-audio-active-owner\n'
        for name in ALL_UNITS:
            path=Path('/etc/systemd/user')/(name+'.d')/'95-frd-route-owner-gate.conf'
            need(trusted(path)==gate_dropin,'exact root gate on each standard daemon/socket')
        self.no_competing_audio()
        return dict(boot_id=boot,kernel=k,card=card)
    def gate_payload(self):
        invocation=os.environ.get('INVOCATION_ID','');need(re.fullmatch('[0-9a-f]{32}',invocation),'actual root lease invocation for start gate')
        return encoded(dict(schema='frd-root-audio-start-gate-v1',boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),invocation_id=invocation,spec_sha256=sha(encoded(self.spec))))
    def open_start_gate(self):
        need(os.geteuid()==0 and not os.path.lexists(START_GATE),'exclusive root-owned audio activation gate')
        body=self.gate_payload();self.journal('START-GATE-INTENT',dict(path=str(START_GATE),sha256=sha(body)))
        fd=os.open(START_GATE,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o644)
        with os.fdopen(fd,'wb') as stream:os.fchmod(stream.fileno(),0o644);stream.write(body);stream.flush();os.fsync(stream.fileno())
    def close_start_gate(self):
        if not os.path.lexists(START_GATE):return
        need(trusted(START_GATE)==self.gate_payload(),'foreign activation gate preserved')
        START_GATE.unlink()
    def preflight(self):
        need(os.geteuid()==0,'root named-control route lease');need(not os.path.lexists(START_GATE),'old start gate requires explicit inspection');self.immutable();units={n:self.unit(n) for n in ALL_UNITS};need(all(v.get('ActiveState')=='inactive' and self.drained(v) and self.cgroup_quiet(n,v) for n,v in units.items()) and not self.jobs(),'all reviewed user audio services/sockets and cgroups must initially be inactive without scoped pending jobs; no blind restart')
        self.all_pcm_closed();card=self.spec['card'];lib=self.spec['alsa_library'];need(sha(trusted(lib['path']))==lib['sha256'],'pinned ordinary libasound');self.ctl=Controls(lib['path'],card['index'])
        need(self.ctl.card_identity()=={k:card[k] for k in ('index','id','name')},'actual ALSA short name must equal the enumerated-device rule; no guessed device.name')
        controls={n:self.ctl.get(n) for n in (ARM,FAULT)};bridge_controls_valid(controls);self.ctl.resolved_config(card);self.physical_off()
        for n,v in {**OFF,**PREREQ}.items():need(self.get_route(n)==v,'retained exact codec prerequisites: '+n)
    def get_route(self,name):
        need(name in {n for n,_,_ in ROUTE}|set(OFF)|set(PREREQ),'only exact retained codec controls')
        raw=command(['/usr/bin/amixer','-c'+str(self.spec['card']['index']),'cget','name='+name]).stdout.decode();m=re.search(r'^\s*: values=(.*)$',raw,re.M);need(m is not None,'actual codec control read');return m[1].strip()
    def set_route(self,name,value):
        need(any(name==n and value in (old,on) for n,old,on in ROUTE),'only exact nine retained route writes')
        command(['/usr/bin/amixer','-c'+str(self.spec['card']['index']),'cset','name='+name,value]);need(self.get_route(name)==value,'codec control readback')
    def arm(self,on):
        info=self.ctl.get(ARM);need(info is not None and info.get('type')==1 and info.get('count')==1 and info.get('user') is False and info.get('writable') is True,'kernel-only named ARM/OFF control; no user/hardware-name substitution')
        command(['/usr/bin/amixer','-c'+str(self.spec['card']['index']),'cset','name='+ARM,'on' if on else 'off'])
        need(self.ctl.get(ARM)['values']==[int(on)],'kernel ARM/disarm readback')
        if on:need(self.ctl.get(FAULT)['values']==[0],'latched bridge fault; no automatic rearm')
    def physical_off(self):
        text=Path('/sys/bus/i2c/devices/1-0031/frd_pa_state').read_text();need(text.startswith('frd_pa_state_v1 type=0 version=8b '),'actual retained FRD PA physical reader')
        matches=re.findall(r'^38: hw=([0-9a-f]{2}) cache=([0-9a-f]{2})$',text,re.M);need(len(matches)==1 and int(matches[0][0],16)&0x80==0,'physical global output must be OFF; cached value alone is insufficient')
    def pcm_states(self):
        base=Path('/proc/asound/card'+str(self.spec['card']['index']));paths=sorted(base.glob('pcm*/sub*/status'));need(len(paths)==8,'exact onboard eight PCM endpoints');return {str(p):p.read_text() for p in paths}
    def all_pcm_closed(self):need(all(v.strip()=='closed' for v in self.pcm_states().values()),'onboard PCM lease still open')
    def started_owners(self):return dict(self.owned)
    def capture_started(self):
        need(self.start_initial is not None,'owned startup intent required before collecting invocations');errors=[]
        for n in ALL_UNITS:
            try:
                row=self.unit(n);ident=row.get('InvocationID','')
                if ident and ident!='0'*32 and ident!=self.start_initial[n]['InvocationID']:
                    need(re.fullmatch('[0-9a-f]{32}',ident),'actual scoped user audio invocation')
                    if n in self.owned and self.owned[n]['InvocationID']!=ident:
                        # Never adopt or stop a replacement. A fully dead,
                        # empty replacement needs no mutation; an active one
                        # remains an explicit ownership failure.
                        if self.drained(row) and self.cgroup_quiet(n,row,self.owned[n]):
                            continue
                        raise RuntimeError('user audio unit replaced: '+n)
                    # A failed/deactivating invocation may still own processes.
                    self.owned[n]={k:row.get(k,'') for k in (*OWNER_KEYS,'ControlGroup')}
            except BaseException as error:errors.append(str(error))
        self.journal('OWNED-UNITS',self.owned)
        need(not errors,'; '.join(errors))
    def start_audio(self):
        initial={n:self.unit(n) for n in ALL_UNITS};need(all(v.get('ActiveState')=='inactive' and self.drained(v) and self.cgroup_quiet(n,v) for n,v in initial.items()) and not self.jobs(),'audio owner/job/descendant appeared before scoped startup')
        self.start_initial={n:{k:v.get(k,'') for k in OWNER_KEYS} for n,v in initial.items()};self.journal('START-INTENT',self.start_initial);primary=None;self.open_start_gate()
        try:
            command(user('/usr/bin/systemctl','--user','start',*SERVICES),timeout=20)
        except BaseException as error:primary=error
        try:self.capture_started()
        except BaseException as error:
            if primary is None:primary=error
            else:self.journal('START-CAPTURE-ERROR',dict(error=str(error)))
        if primary:raise primary
        need(not self.jobs(),'startup returned with a scoped manager job still pending')
        need(all(n in self.owned for n in SERVICES),'all three standard audio service owners');return dict(self.owned)
    def wait_ready(self,owners):
        end=time.monotonic()+20;settled=None;settled_since=0.
        while time.monotonic()<end:
            # A protocol client can socket-activate a failed server even with
            # Restart=no. Refuse before connecting if our service has exited.
            for name in SERVICES:
                row=self.unit(name);need(row.get('ActiveState')=='active' and row.get('InvocationID')==owners[name]['InvocationID'],'owned audio server exited/replaced before node query: '+name)
            try:result=command(user('/usr/bin/pw-dump'),timeout=min(3,max(.1,end-time.monotonic())),limit=4*1048576,check=False)
            except (HelperDeadline,subprocess.TimeoutExpired) as pending:
                self.journal('NODE-PROTOCOL-PENDING',dict(error_type=type(pending).__name__,retry_is_protocol_query_only=True))
                continue
            rows=None
            if result.returncode==0 and result.stdout.strip():
                try:rows=json.loads(result.stdout)
                except json.JSONDecodeError:pass
            if not isinstance(rows,list):
                self.journal('NODE-PROTOCOL-PENDING',dict(returncode=result.returncode,stdout_prefix=result.stdout[:512].decode(errors='replace'),stderr_prefix=result.stderr[:2048].decode(errors='replace')))
                time.sleep(.1);continue
            if isinstance(rows,list):
                nodes=[v for v in rows if v.get('type')=='PipeWire:Interface:Node'];selected=[v for v in nodes if v.get('info',{}).get('props',{}).get('node.name')==NODE]
                if len(selected)==1:
                    props=selected[0]['info']['props'];need(props.get('media.class')=='Audio/Sink' and props.get('api.alsa.path')==PCM,'actual node must use named playback-only PCM, never raw hw/plughw/default')
                    need(not any(v.get('info',{}).get('props',{}).get('api.alsa.card')==str(self.spec['card']['index']) and v.get('info',{}).get('props',{}).get('node.name')!=NODE for v in nodes),'unexpected onboard capture/voice/FM/ACP node')
                    # Observe the actual SPA Props, not the config hint. The
                    # later listening step selects a low ordinary volume and
                    # unmutes this exact node; it is not a permanent cap.
                    actual=selected[0]['info'].get('params',{}).get('Props',[])
                    policy=startup_policy(self.spec)
                    mixers=[v for v in actual if isinstance(v,dict) and 'mute' in v]
                    need(len(mixers)==1 and type(mixers[0]['mute']) is bool,'actual software mixer mute state')
                    if policy=='validation':need(muted_node_props(actual),'new validation sink must actually be muted before listening step')
                    need(type(selected[0].get('id')) is int and str(props.get('object.serial','')).isdigit(),'actual sink id/serial for the later scoped listening step')
                    if policy=='desktop':
                        # The ordinary server uses an opt-scoped SPA fix. Verify
                        # its actual mapping rather than accepting config only.
                        plugin=Path('/opt/frd-pipewire142-preformat-props-v1/spa-0.2/audioconvert/libspa-audioconvert.so')
                        need(str(plugin) in self.spec['pinned_files'],'reviewed preformat Props fix required')
                        st=plugin.stat();maps=Path('/proc',owners['pipewire.service']['MainPID'],'maps').read_text().splitlines()
                        mapped=[v.split(maxsplit=5) for v in maps if len(v.split(maxsplit=5))==6 and v.split(maxsplit=5)[5].endswith('/audioconvert/libspa-audioconvert.so')]
                        need(mapped and all(v[5]==str(plugin) and int(v[4])==st.st_ino for v in mapped),'actual standard server must load reviewed Props notification fix')
                        if not user_policy_ready(rows,owners['wireplumber.service']['MainPID']):
                            self.journal('POLICY-PENDING',dict(reason='owned session policy/default selection not ready'))
                            time.sleep(.1);continue
                        if not restored_props_match(mixers[0],saved_speaker_props()):
                            self.journal('POLICY-PENDING',dict(reason='ordinary saved volume/mute restoration not settled'))
                            time.sleep(.1);continue
                        signature=encoded({k:mixers[0].get(k) for k in ('mute','volume','channelVolumes','channelMap')})
                        if settled!=signature:settled=signature;settled_since=time.monotonic()
                        if time.monotonic()-settled_since<.25:time.sleep(.1);continue
                    self.node_identity={'id':selected[0]['id'],'serial':str(props['object.serial'])}
                    self.journal('MUTED-NODE-READY' if policy=='validation' else 'DESKTOP-NODE-READY',dict(self.node_identity,mute=mixers[0]['mute']))
                    return
            time.sleep(.1)
        raise RuntimeError('bounded explicit sink readiness did not converge')
    def observe(self,owners):
        # Fault/Arm have no kernel control notification on worker failure:
        # poll them every controller iteration, never auto-rearm. Expensive
        # immutable/package checks are periodic, not a busy desktop loop.
        self.desktop_session()
        now=time.monotonic()
        if now>=self.next_static:self.immutable();self.next_static=now+60
        for n,owner in owners.items():
            row=self.unit(n);need(row.get('ActiveState')=='active' and row.get('InvocationID')==owner['InvocationID'],'owned standard audio unit lost/replaced')
        need(self.ctl.get(ARM)['values']==[1] and self.ctl.get(FAULT)['values']==[0],'bridge revoked/faulted; never auto-rearm')
        if now>=self.next_routes:
            for n,_,on in ROUTE:need(self.get_route(n)==on,'retained route changed; no automatic repair')
            self.next_routes=now+5
        for p,state in self.pcm_states().items():
            if '/pcm0p/' not in p:need(state.strip()=='closed','capture/voice/FM/other onboard PCM opened')
            else:
                hw=Path(p).with_name('hw_params').read_text()
                if hw.strip()!='closed' and 'no setup' not in hw:
                    fields=dict(l.split(':',1) for l in hw.splitlines() if ':' in l);need(fields.get('format','').strip()=='S16_LE' and fields.get('channels','').strip()=='2' and fields.get('rate','').strip().split()[0]=='48000' and fields.get('period_size','').strip()=='960' and fields.get('buffer_size','').strip()=='3840','actual negotiated S16 stereo48k period960/buffer3840; config hints alone are not proof')
    def stop_audio(self,owners):
        selected=[];errors=[]
        if self.start_initial is not None:
            try:self.capture_started()
            except BaseException as error:errors.append(str(error))
        owners={**owners,**self.owned}
        for n,owner in owners.items():
            try:
                need(n in ALL_UNITS,'owned audio unit scope');row=self.unit(n)
                if self.drained(row) and self.cgroup_quiet(n,row,owner):continue
                need(row.get('InvocationID')==owner['InvocationID'],'foreign replacement unit preserved: '+n);selected.append(n)
            except BaseException as error:errors.append(str(error))
        if selected:
            try:
                result=command(user('/usr/bin/systemctl','--user','stop',*selected),timeout=25,check=False)
                if result.returncode:errors.append('owned audio stop transport exit='+str(result.returncode))
            except BaseException as error:errors.append(str(error))
        end=time.monotonic()+8
        while time.monotonic()<end:
            rows=[self.unit(n) for n in selected]
            if all(self.drained(r) and self.cgroup_quiet(r['Id'],r,owners[r['Id']]) for r in rows):
                # A timed-out start client does not cancel systemd's queued
                # jobs. Unknown/pending jobs are never guessed or canceled.
                # OFF is already requested; refuse successful drain/restore.
                if self.jobs():errors.append('scoped manager job remains pending; no inferred cancellation')
                if not all(self.drained(row) and self.cgroup_quiet(n,row,owners.get(n)) for n in ALL_UNITS for row in (self.unit(n),)):errors.append('unowned audio unit/descendant remains live; preserved')
                need(not errors,'; '.join(errors));return
            need(all(r.get('InvocationID','') in ('',owners[r['Id']]['InvocationID']) for r in rows),'foreign replacement during stop drain');time.sleep(.05)
        raise RuntimeError('owned audio service/socket drain did not converge')
