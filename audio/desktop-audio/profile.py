"""Explicit old-version playback profile. No import actions or installation."""
import hashlib,json,re

PCM='frd_speaker_playback_v3'
NODE='frd.desktop.speaker'
ARM='FRD Speaker Playback Switch'
FAULT='FRD Speaker Playback Fault'
BRIDGE_SOURCE='50f05c78280e8c37180f809faf355a69fc12009134d04e23848041615a481e51'
ROUTE_SOURCE='c48d2d5cfa91d6c2c9d03d7fc598d980605dd7f2b424782652d767b8672f70b0'
ROUTE=[('DACL MIXER DSP IF8 SWITCH','off','on'),('DACR MIXER DSP IF8 SWITCH','off','on'),
 ('MIXERL S1L MUX SWITCH','off','on'),('MIXERR S1R MUX SWITCH','off','on'),
 ('M1L MUX','0','4'),('M1R MUX','0','4'),('S4 IF CLK EN','off','on'),
 ('S4 OL SWITCH SWITCH','off','on'),('S4 OR SWITCH SWITCH','off','on')]
OFF={'SP IL SWITCH SWITCH':'off','SP IR SWITCH SWITCH':'off','EP SWITCH SWITCH':'off',
 'HPDAC_I2V SWITCH':'off','HPL MUX':'2','HPR MUX':'2','LOL MUX':'4','LOR MUX':'4'}
PREREQ={'MIXERL S1 MUX':'0','MIXERR S1 MUX':'0','DACL MUX':'1','DACR MUX':'1','S4 IF FS CFG':'4'}
SERVICES=('pipewire.service','pipewire-pulse.service','wireplumber.service')
SOCKETS=('pipewire.socket','pipewire-pulse.socket')
VERSIONS={'rtkit':'0.13-5.1+b1','libasound2t64:arm64':'1.2.14-1+deb13u1','pipewire:arm64':'1.4.2-1',
 'libspa-0.2-modules:arm64':'1.4.2-1','pipewire-pulse':'1.4.2-1','pipewire-alsa:arm64':'1.4.2-1','wireplumber':'0.5.8-2'}

class DesktopSessionEnded(Exception):
    pass

def need(ok,why):
    if not ok:raise RuntimeError(why)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def encoded(value):return (json.dumps(value,sort_keys=True,indent=2)+'\n').encode()

def card_valid(card):
    need(type(card.get('index')) is int and 0<=card['index']<32 and re.fullmatch('[A-Za-z0-9_]{1,31}',card.get('id','')),'actual canonical ALSA card index/id')
    need(isinstance(card.get('name'),str) and 0<len(card['name'])<=128 and not any(c in card['name'] for c in '\0\n\r'),'actual card name')
    return card

def bridge_controls_valid(controls):
    for name,writable in ((ARM,True),(FAULT,False)):
        row=controls.get(name,{})
        need(row.get('type')==1 and row.get('count')==1 and row.get('user') is False and row.get('readable') is True and row.get('writable') is writable,'missing actual kernel bridge control ABI: '+name)
    need(controls[ARM]['values']==[0] and controls[FAULT]['values']==[0],'bridge must initially be disarmed and fault-free; no auto fault recovery')

def startup_policy(spec):
    value=spec.get('startup_policy','validation')
    need(value in ('validation','desktop'),'known explicit audio startup policy')
    return value

def render(card,policy='validation'):
    startup_policy({'startup_policy':policy})
    card_valid(card);index=card['index'];ident=card['id'];quote=json.dumps
    alsa=f'''# Normal playback. PipeWire owns desktop volume; no additional softvol cap.
# Kernel bridge-v6 uses the actual board DT PA gain. Not installed by preparation.
pcm.{PCM} {{
    type asym
    playback.pcm {{ type hw card "{ident}" device 0 subdevice 0 }}
}}
'''
    props={'factory.name':'api.alsa.pcm.sink','node.name':NODE,'node.description':'Built-in Speaker',
      'media.class':'Audio/Sink','api.alsa.path':PCM,'api.alsa.period-size':960,'api.alsa.period-num':4,
      'api.alsa.headroom':0,'api.alsa.start-delay':0,'api.alsa.disable-mmap':True,
      'api.alsa.use-chmap':False,'api.alsa.multi-rate':False,'audio.format':'S16LE','audio.rate':48000,
      'audio.allowed-rates':[48000],'audio.channels':2,'audio.position':['FL','FR'],
      'node.latency':'960/48000','node.pause-on-idle':True,'node.suspend-on-idle':True,
      'session.suspend-timeout-seconds':2,'priority.session':2000,
      # Initial mute for this bounded integration test, not a volume ceiling.
      'node.param.Props':{'mute':True},
      'adapter.auto-port-config':{'mode':'dsp','monitor':False,'control':False,'position':'preserve'}}
    if policy=='desktop':
        # WirePlumber state-stream.lua restores this stable node's saved mute
        # and channel volumes. This is only the first-use fallback volume.
        props['state.default-volume']=.35**3
        props['node.param.Props']={'mute':False,'channelVolumes':[.35**3,.35**3]}
    pipewire='# Explicit playback node only. No ALSA/ACP/UCM device enumerator.\ncontext.objects = '+json.dumps([{'factory':'adapter','args':props}],indent=2)+'\n'
    rules=[{'matches':[{'api.alsa.card':str(index),'api.alsa.path':'hw:'+str(index),'api.alsa.card.name':card['name']}],
      'actions':{'update-props':{'device.disabled':True}}}]
    wireplumber='# Only this exact freshly identified ALSA card is excluded before ACP creation.\n# Existing camera/other quarantine files must remain unchanged.\nmonitor.alsa.rules = '+json.dumps(rules,indent=2)+'\n'
    default=f'''# Ordinary ALSA playback goes through PipeWire; no capture or raw fallback.
pcm.!default {{
    type asym
    playback.pcm {{ type pipewire playback_node "{NODE}" }}
}}
ctl.!default {{ type pipewire }}
'''
    return {'90-frd-speaker-playback-v3.conf':alsa.encode(),'99-zz-frd-playback-default-v1.conf':default.encode(),'80-frd-speaker-spa-v1.conf':pipewire.encode(),'80-frd-speaker-no-acp-v1.conf':wireplumber.encode()}

class Lease:
    """Concrete ordering, with kernel-only PA gain/enable and scoped backends.

    The backend methods are implemented by LinuxBackend. No raw PA ioctl,
    register write, hardware volume mapping or ACP operation is available.
    """
    def __init__(self,backend,journal):self.b=backend;self.journal=journal;self.before=None;self.mutated=False;self.owners={}
    def start(self):
        self.b.preflight();self.before={n:self.b.get_route(n) for n,_,_ in ROUTE}
        need(self.before=={n:old for n,old,_ in ROUTE},'exact direct-S1 route baseline required')
        self.journal('INTENT',dict(before_route=self.before,route_source=ROUTE_SOURCE,bridge_source=BRIDGE_SOURCE,acceptance_issued=False))
        # Kernel switch0 is synchronous OFF/disarm. Check actual physical OFF,
        # including its already-zero/no-I/O path, before changing any route.
        self.mutated=True;self.b.arm(False);self.b.physical_off()
        for name,_,value in ROUTE:self.b.set_route(name,value)
        self.b.arm(True);self.b.physical_off()
        try:
            self.owners=self.b.start_audio();self.b.wait_ready(self.owners);self.b.observe(self.owners)
            self.journal('READY',dict(owners=self.owners,hearing_accepted=False,ordinary_app_acceptance=False))
        except BaseException:
            self.owners=self.b.started_owners();raise
    def observe(self):self.b.observe(self.owners)
    def cleanup(self):
        errors=[]
        def attempt(label,fn):
            try:fn();return True
            except BaseException as error:errors.append(dict(step=label,error=str(error)));return False
        off_proven=False
        if self.mutated:
            attempt('close_root_start_gate',self.b.close_start_gate)
            off_requested=attempt('physical_OFF_first',lambda:self.b.arm(False));off_observed=attempt('physical_OFF_readback',self.b.physical_off);off_proven=off_requested and off_observed
        # Attempt owned daemon stop even if physical OFF readback failed.
        stopped=attempt('owned_audio_stop',lambda:self.b.stop_audio(self.owners));closed=False
        try:self.b.all_pcm_closed();closed=True
        except BaseException as error:errors.append(dict(step='PCM_closed',error=str(error)))
        if self.mutated and stopped and closed and off_proven and self.before is not None:
            for name,_,ours in reversed(ROUTE):
                def restore(n=name,value=ours):
                    actual=self.b.get_route(n);need(actual in (value,self.before[n]),'foreign changed route preserved: '+n)
                    if actual!=self.before[n]:self.b.set_route(n,self.before[n])
                attempt('restore:'+name,restore)
        if self.mutated:attempt('physical_OFF_final',self.b.physical_off)
        result=dict(errors=errors,PCM_closed=closed,owned_audio_drained=stopped,automatic_rearm=False,acceptance_issued=False)
        self.journal('CLEANUP',result);return result
