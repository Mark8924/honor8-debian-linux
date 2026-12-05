#!/usr/bin/env python3
"""Linux readiness adapter for reviewed Huawei BFMR ABI; default is CHECK ONLY.

No raw partition writes, reboot, timer-disable or global BFMR-disable API.
Incident capture/alias validation is delegated to the separately reviewed
producer. This source candidate is not installed or executed on the phone.
"""
from pathlib import Path
import argparse
import array
import ctypes
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
import types

SET_BOOT_STAGE = 0x40044207
GET_BOOT_STAGE = 0x80044206
GET_TIMER_STATUS = 0x80044201
BOOT_SUCCESS = 0x7fffffff
PROFILE_FROZEN = True
# Exact actual UTS identity confirmed by parent and AUDIT-v3.json.
RELEASE = '4.4.23-frd13'
VERSION = '#13 SMP PREEMPT Wed Oct 28 06:20:22 CST 2026'
SERVICES = ('NetworkManager.service', 'ssh.service', 'frd-lomiri-session.service')
HEALTH_KEYS = {'normal_mode', 'root_p61_ext4_frdroot', 'pid1_systemd',
               'NetworkManager_active', 'ssh_active', 'lomiri_active', 'usb_provisioned'}


class Refused(RuntimeError):
    pass


def need(ok, text):
    if not ok:
        raise Refused(text)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value)


def normal_boot_flags(cmdline):
    """Exact required flags; optional eRecovery flag defaults to absent.

    The observed #11 normal boot emits enter_recovery=0 and hw_bfm_enable=1
    but omits enter_erecovery. Accept only absence or one explicit zero for
    that optional field. Bare tokens, duplicates and every other value fail.
    """
    def values(name):
        return [v for v in cmdline if v == name or v.startswith(name + '=')]
    return (values('enter_recovery') == ['enter_recovery=0'] and
            values('hw_bfm_enable') == ['hw_bfm_enable=1'] and
            values('enter_erecovery') in ([], ['enter_erecovery=0']))


def decode(data):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            need(key not in out, 'duplicate JSON key')
            out[key] = value
        return out
    return json.loads(data, object_pairs_hook=unique)


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2) + '\n').encode()


def private_file(path, limit=1024 * 1024):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
             info.st_uid == os.geteuid() and not stat.S_IMODE(info.st_mode) & 0o077 and
             info.st_size <= limit, 'private file mode/type/size/owner differs')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
        need(len(data) <= limit, 'private file grew beyond limit')
        return data
    finally:
        os.close(fd)


def private_directory(path):
    info = path.lstat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and
         not stat.S_IMODE(info.st_mode) & 0o077, 'private directory differs')


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class AttemptStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        private_directory(self.directory)

    def write_exclusive(self, name, value):
        fd = os.open(self.directory / name,
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            data = encode(value)
            with os.fdopen(fd, 'wb', closefd=False) as stream:
                stream.write(data);stream.flush();os.fsync(fd)
        finally:
            os.close(fd)
        sync_dir(self.directory)

    def reserve(self, value):
        self.write_exclusive('READY-ATTEMPT.json', value)
        # Linux syncfs makes the attempt reservation durable before ioctl SET.
        libc = ctypes.CDLL(None, use_errno=True)
        need(hasattr(libc, 'syncfs'), 'syncfs unavailable; no SET permitted')
        libc.syncfs.argtypes = [ctypes.c_int];libc.syncfs.restype = ctypes.c_int
        fd = os.open(self.directory, os.O_RDONLY)
        try:
            if libc.syncfs(fd):
                raise OSError(ctypes.get_errno(), 'attempt syncfs failed')
        finally:
            os.close(fd)

    def finish(self, value):
        self.write_exclusive('READY-RESULT.json', value)

    def completion_present(self):
        # lstat also notices dangling links and malformed partial artifacts.
        for name in ('READY-ATTEMPT.json', 'READY-RESULT.json', 'post-success'):
            try:
                (self.directory / name).lstat()
                return True
            except FileNotFoundError:
                pass
        return False


def private_json(path):
    raw = private_file(path)
    value = decode(raw)
    need(raw == encode(value), 'completion JSON is not canonical')
    return value, raw


def completion_health(health, receipt):
    need(isinstance(health, dict) and isinstance(health.get('gates'), dict) and
         set(health['gates']) == HEALTH_KEYS and
         all(value is True for value in health['gates'].values()),
         'completion health gates differ')
    need(health.get('boot_id') == receipt['boot_id'] and
         health.get('kernel_release') == receipt['kernel_release'] == RELEASE and
         health.get('kernel_version_sha256') == receipt['kernel_version_sha256'] == sha(VERSION.encode()),
         'completion health boot/kernel differs')


def completed_ready_archive(producer, receipt_path, receipt, receipt_sha, health):
    """Validate the existing exclusive completion chain without writing files.

    The frozen producer is unchanged. Its existing immutable-receipt reader,
    bounded file reader and pure comparator validate the historical proof.
    """
    directory = receipt_path.parent
    need(producer.validate_receipt(receipt_path, check_live=False) == receipt and
         sha(private_file(receipt_path)) == receipt_sha, 'completion receipt differs')
    need(directory.name == receipt['boot_id'] and receipt['runtime']['boot_id'] == receipt['boot_id'] and
         receipt['aliases']['enabled'] is True, 'completion directory/aliases differ')
    completion_health(health, receipt)
    attempt, _ = private_json(directory / 'READY-ATTEMPT.json')
    result, _ = private_json(directory / 'READY-RESULT.json')
    need(isinstance(attempt, dict) and set(attempt) == {
        'boot_id', 'receipt_sha256', 'stage_before', 'timer_before', 'health',
        'pre_metadata', 'intended_stage'}, 'completion attempt schema differs')
    need(attempt['boot_id'] == receipt['boot_id'] and attempt['receipt_sha256'] == receipt_sha and
         type(attempt['intended_stage']) is int and attempt['intended_stage'] == BOOT_SUCCESS and
         type(attempt['stage_before']) is int and -2**31 <= attempt['stage_before'] < 2**31 and
         attempt['stage_before'] != BOOT_SUCCESS and type(attempt['timer_before']) is int and
         attempt['timer_before'] in (0, 1), 'completion attempt identity/stage differs')
    completion_health(attempt['health'], receipt)
    expected_pre = {'valid': True, 'check_live': True, 'runtime': receipt['runtime'],
                    'receipt_sha256': receipt_sha, 'plan_sha256': receipt['plan_sha256'],
                    'partitions_sha256': {label: row['read1']['sha256']
                                          for label, row in receipt['partitions'].items()}}
    need(encode(attempt['pre_metadata']) == encode(expected_pre), 'completion precheck binding differs')
    need(isinstance(result, dict) and set(result) == {
        'state', 'marked', 'boot_id', 'receipt_sha256', 'stage', 'timer_status',
        'metadata', 'no_raw_partition_writes_by_client'}, 'completion result schema differs')
    need(result['state'] == 'READY' and result['marked'] is True and
         result['boot_id'] == receipt['boot_id'] and result['receipt_sha256'] == receipt_sha and
         type(result['stage']) is int and result['stage'] == BOOT_SUCCESS and
         type(result['timer_status']) is int and result['timer_status'] == 0 and
         result['no_raw_partition_writes_by_client'] is True, 'completion result is not accepted READY')
    metadata = result['metadata']
    need(isinstance(metadata, dict) and set(metadata) == {
        'valid', 'comparison', 'postcomparison_sha256', 'path', 'all_async_operations_complete_proven'} and
         metadata['valid'] is True and metadata['path'] == 'post-success/COMPARISON.json' and
         metadata['all_async_operations_complete_proven'] is False, 'completion metadata schema differs')
    post = directory / 'post-success'
    private_directory(post)
    need(post.resolve(strict=True) == post, 'completion post directory is not canonical')
    intent, _ = private_json(post / 'INTENT.json')
    need(intent == {'schema': 'frd-bfmr-capture-v1', 'state': 'POST_READ_ONLY_INTENT',
                    'pre_receipt_sha256': receipt_sha}, 'completion post intent differs')
    document, raw = private_json(post / 'COMPARISON.json')
    need(sha(raw) == metadata['postcomparison_sha256'] and isinstance(document, dict) and
         set(document) == {'schema', 'runtime', 'files', 'comparison', 'pre_receipt_sha256', 'block_writes'} and
         document['schema'] == 'frd-bfmr-postcomparison-v1' and document['runtime'] == receipt['runtime'] and
         document['pre_receipt_sha256'] == receipt_sha and type(document['block_writes']) is int and
         document['block_writes'] == 0, 'completion comparison binding differs')
    need(isinstance(document['files'], dict) and set(document['files']) == set(producer.VALIDATORS),
         'completion post role set differs')
    before, after = {}, {}
    for label, row in receipt['partitions'].items():
        saved = document['files'][label]
        need(isinstance(saved, dict) and set(saved) == {'read1', 'read2'}, 'completion post read pair differs')
        for key in ('read1', 'read2'):
            need(isinstance(saved[key], dict) and saved[key].get('path') == label + '-' + key + '.bin',
                 'completion post filename differs')
        first = producer.receipt_file(post, saved['read1'])
        second = producer.receipt_file(post, saved['read2'])
        need(first == second and len(first) == row['bytes_captured'], 'completion post double read differs')
        before[label] = producer.receipt_file(directory, row['read1'])
        after[label] = first
    comparison = producer.compare_metadata(before, after)
    need(encode(comparison) == encode(document['comparison']) == encode(metadata['comparison']) and
         comparison['metadata_expected'] is True and
         comparison['all_async_operations_complete_proven'] is False,
         'completion saved metadata proof differs')
    return {'before': before, 'postcomparison_sha256': sha(raw)}


def current_ready_metadata(producer, receipt_path, receipt, proof):
    """Use old producer read-only primitives; no new postcapture or policy hook."""
    plan = decode(producer.receipt_file(receipt_path.parent, receipt['plan_file']))
    native = producer.Native(plan)
    try:
        runtime, device, identities, gpt = native.identity()
        need(runtime == receipt['runtime'] and device == receipt['device'], 'completion live boot/device differs')
        need(set(gpt) == set(receipt['gpt']) and
             all(sha(data) == receipt['gpt'][name]['sha256'] for name, data in gpt.items()),
             'completion live GPT differs')
        for label, row in receipt['partitions'].items():
            need(all(row.get(key) == value for key, value in identities[label].items()),
                 'completion live role differs')
        native.validate_aliases(identities)
        after = {}
        for label, row in receipt['partitions'].items():
            first = native.read_partition(label, row['bytes_captured'])
            second = native.read_partition(label, row['bytes_captured'])
            need(first == second and len(first) == row['bytes_captured'], 'completion live double read differs')
            after[label] = first
        native.check_unchanged(runtime, identities)
        comparison = producer.compare_metadata(proof['before'], after)
        need(comparison['metadata_expected'] is True, 'completion live metadata differs from reviewed effects')
        return {'valid': True, 'comparison': comparison,
                'postcomparison_sha256': proof['postcomparison_sha256'],
                'all_async_operations_complete_proven': False}
    finally:
        native.close()


def validate_policy(receipt, receipt_sha, policy, host_ack):
    need(policy.get('schema') == 'frd-linux-boot-ready-policy-v1' and
         policy.get('incident_archive_confirmed') is True and
         valid_sha(policy.get('incident_receipt_sha256')) and
         valid_sha(policy.get('effects_review_sha256')) and
         policy.get('producer_sha256') == receipt.get('producer_sha256') and
         valid_sha(policy.get('capture_plan_sha256')) and
         policy.get('capture_plan_sha256') == receipt.get('plan_sha256') and
         valid_sha(policy.get('parent_emmc_cid_sha256')) and
         policy.get('parent_emmc_cid_sha256') == receipt.get('device', {}).get('parent_emmc_cid_sha256'),
         'readiness policy differs')
    allowed = set(policy.get('allowed_persistent_partitions', []))
    need({'dfx', 'bootfail_info', 'rrecord'} <= allowed <=
         {'dfx', 'bootfail_info', 'rrecord', 'reserved2'}, 'unreviewed persistent effect set')
    need(policy.get('nv_oeminfo_securestorage_writes') is False, 'forbidden storage effect')
    if receipt.get('capture_mode') == 'incident':
        need(policy['incident_receipt_sha256'] == receipt_sha and
             isinstance(host_ack, dict) and host_ack.get('schema') == 'frd-bfmr-mac-archive-ack-v1' and
             host_ack.get('receipt_sha256') == receipt_sha and
             host_ack.get('boot_id') == receipt.get('boot_id') and
             host_ack.get('parent_emmc_cid_sha256') == policy['parent_emmc_cid_sha256'] and
             host_ack.get('verified_on_mac') is True, 'first incident not preserved on Mac')
    else:
        need(receipt.get('capture_mode') == 'per-boot', 'unknown capture mode')


def run_ready(backend, store, receipt, receipt_sha, policy, host_ack=None, mark=False):
    """The function under test and the production orchestration; no SET retry."""
    need(PROFILE_FROZEN and isinstance(RELEASE, str) and isinstance(VERSION, str),
         '#13 exact audited build tuple is not frozen')
    need(receipt.get('schema') == 'frd-bfmr-capture-v1' and valid_sha(receipt_sha) and
         receipt.get('validation', {}).get('all_passed') is True, 'capture not fully validated')
    health = backend.health()
    need(set(health['gates']) == HEALTH_KEYS and all(v is True for v in health['gates'].values()),
         'real Linux health is not ready')
    need(health['kernel_release'] == receipt.get('kernel_release') == RELEASE and
         health['kernel_version_sha256'] == receipt.get('kernel_version_sha256') == sha(VERSION.encode()) and
         health['boot_id'] == receipt.get('boot_id'), 'capture is from another kernel/boot')
    validate_policy(receipt, receipt_sha, policy, host_ack)
    if store.completion_present():
        # Any partial/failed chain refuses here, never falling through to SET.
        return backend.confirm_completed_ready(receipt, receipt_sha, health)
    # Producer rechecks private file bytes, BFI/rrecord structure, CID/geometry
    # and all live aliases here. It must not repair or mutate any metadata.
    pre = backend.prevalidate(receipt)
    need(pre.get('valid') is True, 'live metadata precheck failed')
    before_stage = backend.get_stage()
    before_timer = backend.get_timer()
    if not mark:
        return {'state': 'CHECK_ONLY', 'marked': False, 'stage': before_stage,
                'timer_status': before_timer, 'health': health, 'metadata': pre}
    if before_stage == BOOT_SUCCESS:
        backend.sleep(5)
        stage, timer = backend.get_stage(), backend.get_timer()
        post = backend.postvalidate(receipt, pre)
        need(stage == BOOT_SUCCESS and timer == 0 and post.get('valid') is True,
             'already-success stage lacks timer/metadata proof')
        return {'state': 'ALREADY_READY_OBSERVED', 'marked': False, 'stage': stage,
                'timer_status': timer, 'health': health, 'metadata': post}
    attempt = {'boot_id': health['boot_id'], 'receipt_sha256': receipt_sha,
               'stage_before': before_stage, 'timer_before': before_timer,
               'health': health, 'pre_metadata': pre, 'intended_stage': BOOT_SUCCESS}
    store.reserve(attempt)
    # An error, signal or timeout from this call is an unknown attempt. The
    # exclusive marker remains; neither this code nor the unit retries SET.
    backend.set_stage(BOOT_SUCCESS)
    backend.sleep(5)
    after_stage = backend.get_stage()
    after_timer = backend.get_timer()
    # Timer teardown happens on the5s kernel count-thread tick. Allow a bounded
    # read-only observation grace; this never sends another SET or disables it.
    for _ in range(5):
        if after_timer == 0:
            break
        backend.sleep(1)
        after_stage, after_timer = backend.get_stage(), backend.get_timer()
    post = backend.postvalidate(receipt, pre)
    result = {'state': 'READY' if after_stage == BOOT_SUCCESS and after_timer == 0 and
              post.get('valid') is True else 'POSTCHECK_FAILED', 'marked': True,
              'boot_id': health['boot_id'], 'receipt_sha256': receipt_sha,
              'stage': after_stage, 'timer_status': after_timer, 'metadata': post,
              'no_raw_partition_writes_by_client': True}
    store.finish(result)
    need(result['state'] == 'READY', 'stage/timer/metadata postcheck failed; no SET retry')
    return result


class LinuxBackend:
    def __init__(self, producer, receipt_path):
        self.producer, self.receipt_path, self.fd = producer, receipt_path, None

    def health(self):
        uname = os.uname()
        cmdline = Path('/proc/cmdline').read_text().split()
        normal = normal_boot_flags(cmdline)
        info = os.stat('/')
        node = (Path('/sys/dev/block') / ('%d:%d' % (os.major(info.st_dev), os.minor(info.st_dev)))).resolve(strict=True)
        mounts = [line.split(' - ', 1) for line in Path('/proc/self/mountinfo').read_text().splitlines()]
        mounts = [(left.split(), right.split()) for left, right in mounts if left.split()[4] == '/']
        label = Path('/dev/disk/by-label/FRDROOT')
        label_info = label.stat()
        root = (node.name == 'mmcblk0p61' and (node / 'partition').read_text().strip() == '61' and
                (node.parent / 'device/type').read_text().strip() == 'MMC' and len(mounts) == 1 and
                mounts[0][0][3] == '/' and mounts[0][1][0] == 'ext4' and
                label.resolve(strict=True) == Path('/dev/mmcblk0p61') and
                stat.S_ISBLK(label_info.st_mode) and label_info.st_rdev == info.st_dev)
        markers = Path('/etc/frd-root-location').read_text().splitlines()
        root = root and markers.count('FRD_ROOT=EMMC') == markers.count('LABEL=FRDROOT') == 1
        root = root and Path('/etc/debian_version').read_text().strip().split('.')[0] == '13'
        pid1 = Path('/proc/1/comm').read_text().strip() == 'systemd'
        states = []
        for service in SERVICES:
            call = subprocess.run(['systemctl', 'is-active', '--quiet', service],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
            states.append(call.returncode == 0)
        udc = Path('/sys/kernel/config/usb_gadget/frd-v35/UDC')
        usb = udc.is_file() and bool(udc.read_text().strip()) and stat.S_ISCHR(os.stat('/dev/ttyGS0').st_mode)
        return {'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                'kernel_release': uname.release, 'kernel_version_sha256': sha(uname.version.encode()),
                'gates': dict(zip(['normal_mode', 'root_p61_ext4_frdroot', 'pid1_systemd',
                                  'NetworkManager_active', 'ssh_active', 'lomiri_active', 'usb_provisioned'],
                                 [normal, bool(root), pid1, *states, bool(usb)])),
                'usb_host_presence_required': False, 'network_connection_required': False}

    def prevalidate(self, receipt):
        return self.producer.validate_ready_metadata(self.receipt_path, check_live=True)

    def postvalidate(self, receipt, pre):
        return self.producer.compare_boot_success_metadata(self.receipt_path, pre)

    def confirm_completed_ready(self, receipt, receipt_sha, health):
        proof = completed_ready_archive(self.producer, self.receipt_path, receipt, receipt_sha, health)
        before_stage, before_timer = self.get_stage(), self.get_timer()
        need(type(before_stage) is int and before_stage == BOOT_SUCCESS and
             type(before_timer) is int and before_timer == 0,
             'completion live stage/timer differs')
        self.sleep(5)
        current_health = self.health()
        completion_health(current_health, receipt)
        metadata = current_ready_metadata(self.producer, self.receipt_path, receipt, proof)
        stage, timer = self.get_stage(), self.get_timer()
        need(type(stage) is int and stage == BOOT_SUCCESS and type(timer) is int and timer == 0,
             'completion stage/timer changed during observation')
        return {'state': 'ALREADY_READY_VERIFIED', 'marked': False, 'stage': stage,
                'timer_status': timer, 'health': current_health, 'metadata': metadata}

    def _device(self):
        if self.fd is None:
            fd = os.open('/dev/hw_bfm', os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
            try:
                info = os.fstat(fd)
                need(stat.S_ISCHR(info.st_mode), 'hw_bfm is not a character device')
                expected = Path('/sys/class/misc/hw_bfm/dev').read_text().strip()
                need(expected == '%d:%d' % (os.major(info.st_rdev), os.minor(info.st_rdev)),
                     'hw_bfm device number differs')
            except BaseException:
                os.close(fd);raise
            self.fd = fd
        return self.fd

    def _ioctl(self, request, value):
        data = array.array('i', [value])
        need(data.itemsize == 4, 'BFMR int ABI differs')
        fcntl.ioctl(self._device(), request, data, True)
        return data[0]

    def get_stage(self):return self._ioctl(GET_BOOT_STAGE, 0)
    def get_timer(self):return self._ioctl(GET_TIMER_STATUS, 0)
    def set_stage(self, value):
        need(value == BOOT_SUCCESS, 'only reviewed boot-success stage is allowed')
        self._ioctl(SET_BOOT_STAGE, value)
    def sleep(self, seconds):time.sleep(seconds)
    def close(self):
        if self.fd is not None:
            os.close(self.fd);self.fd = None


def load_producer(path, digest):
    data = path.read_bytes()
    need(valid_sha(digest) and sha(data) == digest, 'reviewed producer source differs')
    module = types.ModuleType('frd_bfmr_reviewed_producer')
    module.__file__ = str(path)
    sys.modules[module.__name__] = module
    exec(compile(data, str(path), 'exec'), module.__dict__)
    for name in ['validate_receipt', 'validate_ready_metadata', 'compare_boot_success_metadata']:
        need(callable(getattr(module, name, None)), 'producer API missing: ' + name)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt-root', type=Path, required=True)
    parser.add_argument('--producer-module', type=Path, required=True)
    parser.add_argument('--mark-ready', action='store_true')
    parser.add_argument('--check-ready', action='store_true')
    args = parser.parse_args()
    need(not (args.mark_ready and args.check_ready), 'choose check or mark')
    need(os.geteuid() == 0, 'root required for the reviewed platform adapter')
    private_directory(args.receipt_root)
    policy = decode(private_file(args.receipt_root / 'incident-archive-confirmed.json'))
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    need(re.fullmatch(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', boot_id), 'invalid boot ID')
    directory = args.receipt_root / 'boots' / boot_id
    private_directory(directory)
    receipt_path = directory / 'RECEIPT.json'
    blob = private_file(receipt_path)
    receipt = decode(blob)
    producer = load_producer(args.producer_module, policy.get('producer_sha256'))
    validated = producer.validate_receipt(receipt_path, check_live=True)
    need(validated == receipt, 'producer receipt interpretation differs')
    host_ack = None
    if receipt.get('capture_mode') == 'incident':
        host_ack = decode(private_file(directory / 'MAC-ARCHIVE-ACK.json'))
    backend = LinuxBackend(producer, receipt_path)
    try:
        result = run_ready(backend, AttemptStore(directory), receipt, sha(blob), policy,
                           host_ack=host_ack, mark=args.mark_ready)
        print(json.dumps({k: result[k] for k in ['state', 'marked', 'stage', 'timer_status']}, sort_keys=True))
    finally:
        backend.close()


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print('FRD_LINUX_BOOT_READY_REFUSED: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
