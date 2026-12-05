#!/usr/bin/python3
"""Fresh current native desktop observation. No BFMR/READY/ROLE mutation."""
from pathlib import Path
import os,time,json
import common as C
import admission,hardware,session_lifetime,contracts


def check():
    C.need(os.geteuid()==0,'read-only root desktop observation required')
    binding=C.binding();admission.current(binding);hardware.configure(binding)
    policy=session_lifetime.policy(binding['spec']);C.need(policy['mode']=='persistent','persistent lifetime not selected')
    raw=C.trusted_read(C.RUN/'LIVE.json',1048576,private=True);live=C.unique(raw)
    owner=C.owner(C.unit(C.GNOME),True)
    C.need(live.get('schema')=='frd-native-session-live-v1' and live.get('boot_id')==C.boot() and
           live.get('guardian_owner')==owner and live.get('running') is True and
           live.get('source_manifest_sha256')==binding['source_manifest_sha256'] and
           live.get('session_lifetime')==policy,'current owned persistent session heartbeat required')
    sample=live.get('sample_monotonic_ns');now=time.monotonic_ns()
    C.need(type(sample) is int and 0<=now-sample<=12_000_000_000,'persistent heartbeat stale')
    shell=live['shell'];C.need(session_lifetime.session_state(C.unit(C.SHELL,user=True),C.unit(C.SEAT),shell,C.starttime)=='RUNNING','actual Shell not running')
    first=Path('/var/lib/frd-gnome-native-standard15/boots')/live['boot_id']/owner['InvocationID']/'FIRST-NATIVE.json'
    proof=C.unique(C.trusted_read(first,8*1048576,private=True))
    C.need(proof.get('boot_id')==live['boot_id'] and proof.get('guardian_owner')==owner and
           proof.get('source_manifest_sha256')==binding['source_manifest_sha256'] and proof.get('shell')==shell,
           'immutable startup proof belongs to another boot/guardian/Shell')
    tier = live['qualification_tier']
    C.need(live.get('functional_ready') is True, 'desktop startup has not completed')
    if tier == 'NORMAL_DESKTOP':
        graphics = proof.get('shell_graphics', {})
        light = proof.get('physical_backlight', {})
        C.need(live.get('startup_tests_run') is False and
               proof.get('startup_tests_run') is False and
               proof.get('qualification_tier') == tier and
               proof.get('functional_ready') is True and
               live.get('native_ready') is False and proof.get('native_ready') is False and
               graphics.get('pid') == shell['pid'] and graphics.get('starttime') == shell['starttime'] and
               {'egl', 'gbm', 'gallium'} <= graphics.get('actual_cohort_mappings', {}).keys() and
               light.get('status') == 'converged',
               'normal desktop startup requires the owned Shell, native libraries and converged backlight')
    else:
        qualification = contracts.validate_live_proof(proof['qualification'], binding, live['boot_id'], shell)
        C.need(tier in session_lifetime.TIERS and
               live['native_ready'] == (tier == 'FULL_STANDARD_APP_AND_REUSE') and
               session_lifetime.qualification_tier(qualification) == tier,
               'honest actual qualification tier required')
    health=hardware.health();hardware.G.admissible(health)
    C.need(C.owner(C.unit(C.GNOME),True)==owner and C.boot()==live['boot_id'],'desktop owner/boot changed during observation')
    return dict(schema='frd-native-persistent-desktop-health-v1',status='CURRENT_OWNED_SESSION_HEALTHY',
                qualification_tier=tier,native_ready=live['native_ready'],functional_ready=True,
                guardian_owner=owner,shell=shell,boot_id=live['boot_id'],
                resource_headroom=session_lifetime.counter_headroom(health['counters']),
                BFMR_calls=0,ready_records_written=False,ROLE_records_written=False,GPU_device_opens=0)


if __name__=='__main__':print(json.dumps(check(),sort_keys=True))
