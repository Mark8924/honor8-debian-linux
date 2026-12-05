#!/usr/bin/python3
"""New native session lifecycle; no old selector/ROLE/READY mutation."""
from pathlib import Path
import os,re,signal,socket,stat,subprocess,sys,time
import common as C
import activation,admission,graphics,hardware,contracts,session_lifetime

STOP=False
STOP_REQUESTED_AT=None
STOP_SIGNALS={signal.SIGTERM,signal.SIGINT,signal.SIGHUP}
QUALIFICATION_BUDGET_SECONDS=75
def interrupted(sig,frame):
    global STOP,STOP_REQUESTED_AT
    if STOP_REQUESTED_AT is None:STOP_REQUESTED_AT=time.monotonic()
    STOP=True

def live_record(state,tier,lifetime,full,observation):
    return {'schema':'frd-native-session-live-v1',
        'boot_id':state['boot_id'],'guardian_owner':state['guardian_owner'],
        'source_manifest_sha256':state['source_manifest_sha256'],
        'shell':state['shell'],'qualification_tier':tier,'session_lifetime':lifetime,
        'startup_tests_run':state['startup_tests_run'],
        'sample_monotonic_ns':time.monotonic_ns(),'running':True,
        'native_ready':full,'functional_ready':True,'observation':observation}

def publish_first(journal,state,description,initial_live):
    # The same display lock is held by run(). Serialize the brief immutable
    # proof/notify commit with stop-signal delivery, rather than raising Python
    # exceptions asynchronously inside a driver/activation mutation.
    with C.readiness_commit(STOP_SIGNALS):
        C.private_write(journal/'FIRST-NATIVE.json',state)
        C.private_write(C.RUN/'STATUS.json',state,exclusive=False)
        # health.service is After=this Type=notify service: it must never race
        # READY against an absent/previous attempt's first heartbeat.
        C.private_write(C.RUN/'LIVE.json',initial_live,exclusive=False)
        C.notify('READY=1\nSTATUS='+description)

def setup_socket():
    st=C.RUN.lstat();C.need(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and st.st_gid==C.UID and
                            stat.S_IMODE(st.st_mode)==0o750,'root:frd0750 runtime required')
    C.need(not os.path.lexists(C.SOCKET),'unknown native rendezvous owner')
    listener=socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET)
    listener.bind(str(C.SOCKET));os.chown(C.SOCKET,0,C.UID);os.chmod(C.SOCKET,0o660)
    listener.listen(4);listener.settimeout(.15);return listener

def serve(listener,state,binding,journal):
    try:conn,_=listener.accept()
    except socket.timeout:return
    with conn:
        conn.settimeout(3);pid,uid,gid=C.peer(conn)
        try:
            C.need(uid==gid==C.UID,'local admitted user credentials required')
            raw=conn.recv(1048577);C.need(len(raw)<=1048576,'rendezvous size')
            request=C.unique(raw)
            C.need(request.get('schema')=='frd-native-standard15-ipc-v1' and request.get('boot_id')==state['boot_id'],'native attempt boot/schema')
            payload=request['payload'];C.need(payload['pid']==pid and payload['starttime']==C.starttime(pid),'live peer PID identity')
            if request['kind']=='seat':
                C.need(state['seat'] is None,'one PAM seat leader per attempt')
                owner=C.owner(C.unit(C.SEAT));C.need(int(owner['MainPID'])==pid,'real seat-unit MainPID')
                seat=C.verify_seat(payload['seat'],pid)
                fresh=C.run(['/usr/bin/loginctl','show-session',seat['session_id'],*sum((['-p',k] for k in C.SESSION_PROPERTIES),[])]).stdout
                current=dict(line.split('=',1) for line in fresh.splitlines() if '=' in line);current['session_id']=seat['session_id']
                C.need(current==seat,'PAM seat changed before admission')
                state['seat']={'metadata':seat,'owner':owner,'pid':pid,'starttime':C.starttime(pid)}
                reply={'source_manifest_sha256':binding['source_manifest_sha256'],'client_environment':{},
                       'activation':activation.begin(seat,{},journal,state['guardian_owner'],binding['source_manifest_sha256'])}
            elif request['kind']=='activation-committed':
                C.need(state['seat'] is not None and state['seat']['pid']==pid,'only owned PAM leader commits activation')
                C.need(not state.get('activation_committed'),'one activation/probe commit per native attempt')
                reply=activation.committed()
                if state['startup_tests_run']:
                    state['pre_shell_shader'] = hardware.pre_shell(
                        binding, state, min(state['startup_deadline'], time.monotonic() + 15),
                        cancelled=lambda: STOP)
                state['activation_committed']=True
            elif request['kind']=='shell':
                C.need(state.get('activation_committed') is True and state['shell'] is None,'owned activation precedes one Shell')
                owner=C.owner(C.unit(C.SHELL,user=True));C.need(owner==payload['owner'] and int(owner['MainPID'])==pid,'actual official Shell unit owner')
                state['shell']={'owner':owner,'pid':pid,'starttime':C.starttime(pid)}
                reply={'source_manifest_sha256':binding['source_manifest_sha256'],'loader_view':graphics.loader_view(binding)}
            else:raise RuntimeError('unsupported native lifecycle request')
            conn.sendall(C.encode({'ok':True,'payload':reply}))
        except C.SessionCancelled:
            raise
        except Exception as error:
            state['ipc_refusals'].append(type(error).__name__+': '+str(error))
            C.private_write(journal/('IPC-REFUSAL-'+str(len(state['ipc_refusals']))+'.json'),{'peer_pid':pid,'error':str(error)})
            conn.sendall(C.encode({'ok':False,'payload':{}}))

class GraphTransportPending(Exception):pass

def stop_gui_app_scopes(remaining):
    # Standard GApplication scopes may outlive the PAM leader. Enumerate only
    # user1000's systemd app namespace and let systemd reap their exact cgroups;
    # do not signal guessed PIDs or stop the user manager/bus.
    result=C.user_run(['/usr/bin/systemctl','--user','list-units','--all','--plain','--no-legend','--no-pager','--type=scope','app-*.scope'],timeout=remaining(3),check=False)
    if result.returncode:raise GraphTransportPending('app scope enumeration transport did not finish')
    names=[]
    for line in result.stdout.splitlines():
        parts=line.split()
        if not parts:continue
        name=parts[0]
        C.need(name.startswith('app-') and name.endswith('.scope') and len(name)<=256 and not any(c in name for c in '\0\n\r /'),'literal standard app scope')
        names.append(name)
    C.need(len(names)<=128,'bounded graphical app scope inventory')
    if names:
        result=C.user_run(['/usr/bin/systemctl','--user','stop',*names],timeout=remaining(5),check=False)
        if result.returncode:raise GraphTransportPending('app scope stop did not finish')

def close_graph(deadline):
    # Shutdown the full official graph, not just Shell's MainPID. This target
    # also orders the stock post-session DBus restart. Bus reconnection while
    # that job drains is expected; no HWC may start during this transaction.
    def remaining(maximum):
        left=deadline-time.monotonic();C.need(left>.05,'bounded graph cleanup deadline; preserve takeover')
        return min(maximum,left)
    try:C.user_run(['/usr/bin/systemctl','--user','start','gnome-session-shutdown.target'],timeout=remaining(12),check=False)
    except (OSError,subprocess.TimeoutExpired):pass  # Continue owned stop/drain after uncertain dispatch.
    C.run(['/usr/bin/systemctl','stop',C.SEAT],timeout=remaining(6),check=False)
    targets=['gnome-session-wayland@gnome.target','gnome-session.target','gnome-session-manager.target']
    while time.monotonic()<deadline:
        try:
            stop_gui_app_scopes(remaining)
            jobs=C.user_run(['/usr/bin/systemctl','--user','list-jobs','--plain','--no-legend','--no-pager'],timeout=remaining(2)).stdout
            pending=any(name in jobs for name in ['gnome-session-shutdown.target','gnome-session-restart-dbus.service'])
            clear=all(C.unit(name,user=True,timeout=remaining(2)).get('ActiveState')=='inactive' for name in targets)
            shellgone=C.unit(C.SHELL,user=True,timeout=remaining(2)).get('MainPID','0')=='0'
            if clear and shellgone and not pending:
                C.need(C.unit(C.SEAT).get('MainPID','0')=='0','PAM worker survives; preserve takeover')
                # PAM/logind closes its device duplicate asynchronously after
                # the unit stops. Keep every holder forbidden while waiting.
                if hardware.G.holders():raise GraphTransportPending('display descriptors still draining')
                hardware.G.no_holders();break
        except (GraphTransportPending,C.CommandFailed,OSError,subprocess.TimeoutExpired):pass
        time.sleep(.25)
    else:raise RuntimeError('official GNOME shutdown/DBus restart did not drain; preserve takeover')
    C.need(C.unit(C.SEAT).get('MainPID','0')=='0','PAM worker survives; preserve takeover')
    return activation.restore(remaining)

def run():
    started=time.monotonic();overall_deadline=started+160
    C.need(os.geteuid()==0,'root native guardian required')
    binding=C.binding();admission.current(binding);C.official_graph()
    lifetime=session_lifetime.policy(binding['spec'])
    startup_tests = lifetime['mode'] == 'qualification'
    own=C.owner(C.unit(C.GNOME));C.need(int(own['MainPID'])==os.getpid(),'actual new guardian MainPID')
    hardware.configure(binding)
    root=Path('/var/lib/frd-gnome-native-standard15');(root/'boots').mkdir(mode=0o700,parents=True,exist_ok=True)
    journal=root/'boots'/C.boot()/own['InvocationID'];journal.parent.mkdir(mode=0o700,exist_ok=True);journal.mkdir(mode=0o700)
    state={'schema':'frd-native-standard15-attempt-v1','boot_id':C.boot(),'guardian_owner':own,
           'source_manifest_sha256':binding['source_manifest_sha256'],'seat':None,'shell':None,
           'native_ready':False,'ipc_refusals':[],'errors':[],
           'normal_path_window_only':startup_tests,'session_lifetime':lifetime,
           'startup_tests_run':startup_tests,
           'fault_policy':binding['spec']['kernel_cohort']['fault_policy']['mode'],
           'startup_deadline':overall_deadline}
    listener=None;lease=None;prepared=False
    for sig in STOP_SIGNALS:signal.signal(sig,interrupted)
    C.set_cancellation(lambda:STOP);hardware.set_cancellation(lambda:STOP)
    try:
        with hardware.display_lock():
            C.need(C.unit('frd-gnome-session.service').get('ActiveState') not in ('active','activating','deactivating'),'existing GNOME7 must complete its own controlled handoff')
            C.need(C.unit(C.HWC).get('ActiveState') not in ('active','activating','deactivating'),'legacy desktop still owns display')
            C.need(C.unit('frd-virgl-renderer.service').get('ActiveState') not in ('active','activating','deactivating'),'legacy vtest GPU host still active')
            hardware.G.preflight(binding=binding,journal=journal,deadline=started+35)
            live=hardware.health();C.need(not live['fault_latched'],'native device has a real latched fault')
            # An adapter can fail after a partial takeover. Its contract must
            # retain an internally owned lease before changing hardware, and
            # owns_display(None) must distinguish that from foreign ownership.
            prepared=True
            lease=hardware.G.prepare_display(binding=binding,journal=journal,deadline=started+35)
            C.need(time.monotonic()<=started+35,'native hardware preparation exceeded its phase budget')
            listener=setup_socket()
            C.run(['/usr/bin/chvt','2']);C.need(Path('/sys/class/tty/tty0/active').read_text().strip()=='tty2','actual VT2 activation required')
            C.run(['/usr/bin/systemctl','start','--no-block',C.SEAT])
            deadline=min(overall_deadline,time.monotonic()+75)
            while not STOP and time.monotonic()<deadline:
                serve(listener,state,binding,journal)
                C.need(C.unit(C.SEAT).get('ActiveState')!='failed','actual PAM bootstrap failed')
                if state['shell'] and C.unit(C.SHELL,user=True).get('ActiveState')=='active':break
            C.need(not STOP and state['shell'] is not None,'native official Shell startup did not converge')
            activation.observe_shell(state['shell'],final=True)
            state['shell_graphics'] = graphics.process_identity(
                state['shell']['pid'], binding['mesa'], {'egl', 'gbm', 'gallium'})
            # Keep the real samples in the attempt even if first-frame convergence fails.
            state['physical_backlight']={}
            state['physical_backlight']=C.brightness(deadline=overall_deadline,observation=state['physical_backlight'])
            if startup_tests:
                state['qualification'] = hardware.qualification(
                    binding, state,
                    min(overall_deadline, time.monotonic() + QUALIFICATION_BUDGET_SECONDS),
                    cancelled=lambda: STOP)
                full = all(state['qualification']['gates'][name] is True
                           for name in contracts.PROOF_GATES)
                tier = session_lifetime.admit(lifetime, state['qualification'])
                description = ('Native standard Mesa/GBM/KMS session fully qualified' if full
                               else 'Functional native GNOME under development qualification')
            else:
                full = False
                tier = 'NORMAL_DESKTOP'
                description = 'Native GNOME desktop ready'
            C.check_cancellation()
            C.need(time.monotonic() <= overall_deadline, 'native desktop startup timed out')
            health = hardware.health()
            hardware.G.admissible(health)
            state['qualification_tier'] = tier
            state['native_ready'] = full
            state['functional_ready'] = True
            state['full_ordinary_app_qualification_accepted'] = full
            description+='; '+lifetime['mode']+' lifetime'
            monitor=session_lifetime.Monitor(lifetime,time.monotonic(),state['boot_id'],
                       C.sha(C.encode(binding['spec']['kernel_cohort'])))
            initial_observation=monitor.observe(health,time.monotonic())
            publish_first(journal,state,description,live_record(state,tier,lifetime,full,initial_observation))
            next_status=time.monotonic()+5
            while not STOP:
                serve(listener,state,binding,journal)
                owned=session_lifetime.session_state(C.unit(C.SHELL,user=True),C.unit(C.SEAT),state['shell'],C.starttime)
                if owned=='NORMAL_LOGOUT':
                    state['normal_owned_logout']=True;interrupted(None,None);break
                health=hardware.health()
                if health['fault_latched']:
                    (root/'faults').mkdir(mode=0o700,exist_ok=True)
                    C.private_write(root/'faults'/(state['boot_id']+'.json'),{'boot_id':state['boot_id'],'health':health,
                        'policy':state['fault_policy'],'automatic_reset_attempted':False})
                    raise RuntimeError('real native GPU hardware fault latched; this policy requires reboot recovery')
                observation=monitor.observe(health,time.monotonic())
                if time.monotonic()>=next_status:
                    C.private_write(C.RUN/'LIVE.json',live_record(state,tier,lifetime,full,observation),exclusive=False)
                    next_status=time.monotonic()+5
                if observation['state']=='QUALIFICATION_WINDOW_COMPLETE':
                    state['controlled_window_completed']=True;interrupted(None,None);break
                time.sleep(1)
    except Exception as error:
        if isinstance(getattr(error,'case_evidence_path',None),str):
            state['terminal_case_evidence_path']=error.case_evidence_path
        if hardware.is_cancellation(error):
            C.need(STOP,'cancellation without an explicit owned stop')
            state['explicit_stop_observed']=True
            state['stop_requested_monotonic']=STOP_REQUESTED_AT
            state['cancelled_case_evidence_path']=getattr(error,'case_evidence_path',None)
        else:state['errors'].append(type(error).__name__+': '+str(error))
    finally:
        # Cancellation applies to work, never to the already-owned graph's
        # stop/drain/compare-restore sequence. Keep the existing 45s budget.
        C.set_cancellation(None);hardware.set_cancellation(None)
        if prepared:
            try:
                cleanup_deadline=time.monotonic()+45
                state['activation_restoration']=close_graph(cleanup_deadline)
                with hardware.display_lock():
                    C.need(time.monotonic()<cleanup_deadline,'owned cleanup budget expired; preserve display')
                    if hardware.G.owns_display(lease):hardware.G.release_display(lease=lease,journal=journal,deadline=cleanup_deadline)
                C.need(time.monotonic()<cleanup_deadline,'owned cleanup budget expired before VT restore')
                C.run(['/usr/bin/chvt','1'],timeout=min(4,cleanup_deadline-time.monotonic()))
            except Exception as error:state['errors'].append('cleanup refused/preserve: '+str(error))
        if listener is not None:listener.close()
        if os.path.lexists(C.SOCKET):C.SOCKET.unlink()
        state['native_ready']=False
        state['functional_ready']=False
        C.private_write(C.RUN/'LIVE.json',{'schema':'frd-native-session-live-v1','boot_id':state['boot_id'],
            'guardian_owner':state['guardian_owner'],'running':False,'native_ready':False,
            'functional_ready':False,'sample_monotonic_ns':time.monotonic_ns()},exclusive=False)
        C.private_write(C.RUN/'STATUS.json',state,exclusive=False)
        C.private_write(journal/'FINAL.json',state)
    return 0 if STOP and not state['errors'] else 1

if __name__=='__main__':
    try:sys.exit(run())
    except Exception as error:print('FRD_NATIVE_STANDARD15_REFUSED='+str(error),file=sys.stderr);sys.exit(1)
