#!/usr/bin/env python3
"""Add guarded UK10.6 job/event correctness to the pinned Panfork source.

The parent generator applies its header/init/import/cache edits first, then
calls transform(text). This module never modifies the upstream or candidate
tree by itself. All new C paths are compiled only for PAN_BASE_UK106.
"""
from __future__ import annotations


ERROR_HELPERS = r'''
#if PAN_BASE_UK106
/* Keep the first actual GPU event code, or a negative host/protocol errno. */
static void
kbase_uk106_record_error(kbase k, int error)
{
        p_atomic_cmpxchg(&k->uk106_error, 0, error);
}

static int
kbase_uk106_errno(kbase k)
{
        int error = p_atomic_read(&k->uk106_error);
        return error < 0 ? -error : EIO;
}
#endif
'''

SYNC_CREATE_BODY = r'''
        struct kbase_syncobj *o = calloc(1, sizeof(*o));
        if (!o)
                return NULL;
        list_inithead(&o->fences);
        pthread_mutex_lock(&k->queue_lock);
        list_add(&o->link, &k->syncobjs);
        pthread_mutex_unlock(&k->queue_lock);
        return o;
'''

SYNC_DESTROY_BODY = r'''
        if (!o)
                return;
        /* The Mesa owner must retain a reference during API entry. A lock
         * cannot make a call through an already-freed raw pointer valid.
         * Wait uses a private snapshot and releases event locks first.
         */
        pthread_mutex_lock(&k->queue_lock);
        list_del(&o->link);
        list_for_each_entry_safe(struct kbase_fence, fence, &o->fences, link) {
                list_del(&fence->link);
                free(fence);
        }
        free(o);
        pthread_mutex_unlock(&k->queue_lock);
'''

SYNC_DUP_BODY = r'''
        if (!o) {
                errno = EINVAL;
                return NULL;
        }
        struct kbase_syncobj *dup = calloc(1, sizeof(*dup));
        if (!dup)
                return NULL;
        list_inithead(&dup->fences);

        /* Snapshot linearization point against submission. Never publish a
         * partially copied object, including on OOM.
         */
        pthread_mutex_lock(&k->queue_lock);
        list_for_each_entry(struct kbase_fence, fence, &o->fences, link) {
                struct kbase_fence *copy = calloc(1, sizeof(*copy));
                if (!copy) {
                        list_for_each_entry_safe(struct kbase_fence, node,
                                                 &dup->fences, link) {
                                list_del(&node->link);
                                free(node);
                        }
                        pthread_mutex_unlock(&k->queue_lock);
                        free(dup);
                        errno = ENOMEM;
                        return NULL;
                }
                copy->slot = fence->slot;
                copy->value = fence->value;
                list_addtail(&copy->link, &dup->fences);
        }
        list_add(&dup->link, &k->syncobjs);
        pthread_mutex_unlock(&k->queue_lock);
        return dup;
'''

SYNC_UPDATE_BODY = r'''
        /* UK106 calls this only on the waiter's private snapshot. No other
         * thread may mutate its list, so only completion state needs a lock.
         * Never take queue_lock while an event wait context is live: a
         * full-pool submit holds queue_lock while it drains completions.
         */
        pthread_mutex_lock(&k->handle_lock);
        list_for_each_entry_safe(struct kbase_fence, fence, &o->fences, link) {
                if (!fence->slot || fence->slot >= 256) {
                        kbase_uk106_record_error(k, -EPROTO);
                        break;
                }
                if (k->event_slots[fence->slot].last > fence->value) {
                        list_del(&fence->link);
                        free(fence);
                }
        }
        pthread_mutex_unlock(&k->handle_lock);
'''

SYNC_WAIT_BODY = r'''
        if (p_atomic_read(&k->uk106_error)) {
                errno = kbase_uk106_errno(k);
                return false;
        }

        /* Capture the submitted fences before taking any event lock.
         * Submit modifies the original under queue_lock; concurrent waiters
         * each own a separate set of target sequences.
         */
        struct kbase_syncobj *snapshot = kbase_syncobj_dup(k, o);
        if (!snapshot)
                return false;
        struct kbase_wait_ctx wait = kbase_wait_init(k, 1000000000LL);
        bool success = false;
        int error = 0;

        while (kbase_wait_for_event(&wait)) {
                if (p_atomic_read(&k->uk106_error)) {
                        error = kbase_uk106_errno(k);
                        break;
                }
                kbase_syncobj_update(k, snapshot);
                if (p_atomic_read(&k->uk106_error)) {
                        error = kbase_uk106_errno(k);
                        break;
                }
                if (list_is_empty(&snapshot->fences)) {
                        success = true;
                        break;
                }
        }

        /* Release event_cnd_lock/event_read_lock before destroy takes queue. */
        kbase_wait_fini(wait);
        if (p_atomic_read(&k->uk106_error)) {
                error = kbase_uk106_errno(k);
                success = false;
        }
        kbase_syncobj_destroy(k, snapshot);
        if (!success)
                errno = error ? error : ETIMEDOUT;
        return success;
'''

EVENT_BODY = r'''
        bool success = p_atomic_read(&k->uk106_error) == 0;

        for (;;) {
                struct base_jd_event_v2 event = {0};
                ssize_t bytes = read(k->fd, &event, sizeof(event));

                if (bytes < 0) {
                        int error = errno;
                        if (error == EINTR)
                                continue;
                        if (error == EAGAIN || error == EWOULDBLOCK)
                                return success && !p_atomic_read(&k->uk106_error);
                        kbase_uk106_record_error(k, -error);
                        errno = error;
                        return false;
                }

                /* A partial record or EOF is never a job completion. */
                if (bytes != (ssize_t)sizeof(event) || !event.atom_number) {
                        kbase_uk106_record_error(k, -EPROTO);
                        errno = EPROTO;
                        return false;
                }

                unsigned nr = event.atom_number;
                pthread_mutex_lock(&k->handle_lock);

                if (!k->uk106_atom_busy[nr] || k->uk106_atom_completed[nr] ||
                    k->uk106_atom_sequence[nr] != event.udata.blob[0]) {
                        /* Do not release an unrelated job on stale input. */
                        kbase_uk106_record_error(k, -EPROTO);
                        pthread_mutex_unlock(&k->handle_lock);
                        errno = EPROTO;
                        return false;
                }

                unsigned count = util_dynarray_num_elements(&k->gem_handles,
                                                            kbase_handle);
                kbase_handle *bos = util_dynarray_begin(&k->gem_handles);
                struct util_dynarray *handles = &k->atom_bos[nr];

                /* Validate before changing any ownership accounting. */
                util_dynarray_foreach(handles, int32_t, h) {
                        if (*h < 0 || (unsigned)*h >= count || !bos[*h].use_count) {
                                kbase_uk106_record_error(k, -EPROTO);
                                pthread_mutex_unlock(&k->handle_lock);
                                errno = EPROTO;
                                return false;
                        }
                }

                util_dynarray_foreach(handles, int32_t, h)
                        --bos[*h].use_count;

                if (k->bo_release) {
                        /* Keep the exact per-job handle array and its owning
                         * BO references until an unlocked dispatcher runs. */
                        k->uk106_atom_completed[nr] = true;
                } else {
                        util_dynarray_fini(handles);
                        k->uk106_atom_busy[nr] = false;
                        k->uk106_atom_sequence[nr] = 0;
                }

                for (unsigned slot = 0; slot < KBASE_SLOT_COUNT; ++slot)
                        if (k->uk106_last_slot[slot] == nr)
                                k->uk106_last_slot[slot] = 0;

                /* Existing syncobj code tests last > submitted sequence. */
                k->event_slots[nr].last = event.udata.blob[0] + 1;

                if (event.event_code != BASE_JD_EVENT_DONE) {
                        kbase_uk106_record_error(k, event.event_code ?
                                               (int)event.event_code : -EPROTO);
                        success = false;
                        fprintf(stderr, "UK10.6 atom %u sequence %"PRIu64
                                " completed with event 0x%x\n", nr,
                                (uint64_t)event.udata.blob[0], event.event_code);
                }

                pthread_mutex_unlock(&k->handle_lock);
        }
'''

RESERVE_AND_SUBMIT = r'''
#if PAN_BASE_UK106
/* queue_lock serializes prepare/ioctl/rollback against other submissions.
 * handle_lock protects BO/atom state; event draining does not need queue_lock.
 */
static bool
kbase_uk106_reserve_atom(kbase k, unsigned *out_nr, uint64_t *out_sequence)
{
        struct kbase_wait_ctx wait = kbase_wait_init(k, 1000000000LL);
        int error = 0;

        for (;;) {
                if (k->dispatch_retired && wait.has_lock) {
                        /* Completion callbacks must run without event locks
                         * before their atom slots can be reserved again. Keep
                         * the original absolute pool-wait deadline. */
                        kbase_wait_fini(wait);
                        wait.has_lock = false;
                        wait.has_cnd_lock = false;
                }
                pthread_mutex_lock(&k->handle_lock);

                if (k->uk106_closing) {
                        error = ESHUTDOWN;
                } else if (p_atomic_read(&k->uk106_error)) {
                        error = kbase_uk106_errno(k);
                } else if (k->job_seq == UINT64_MAX) {
                        /* last = sequence + 1 must not wrap to zero. */
                        error = EOVERFLOW;
                } else {
                        for (unsigned tried = 0; tried < 255; ++tried) {
                                unsigned nr = k->atom_number;
                                if (!nr)
                                        nr = 1;
                                k->atom_number = nr == 255 ? 1 : nr + 1;
                                if (k->uk106_atom_busy[nr])
                                        continue;
                                k->uk106_atom_busy[nr] = true;
                                k->uk106_atom_sequence[nr] = k->job_seq++;
                                *out_nr = nr;
                                *out_sequence = k->uk106_atom_sequence[nr];
                                pthread_mutex_unlock(&k->handle_lock);
                                kbase_wait_fini(wait);
                                return true;
                        }
                }

                pthread_mutex_unlock(&k->handle_lock);
                if (error)
                        break;

                /* A full pool waits for actual poll/read completions. */
                if (!kbase_wait_for_event(&wait)) {
                        error = p_atomic_read(&k->uk106_error) ?
                                kbase_uk106_errno(k) : ETIMEDOUT;
                        break;
                }
        }

        kbase_wait_fini(wait);
        errno = error;
        return false;
}

static int
kbase_uk106_submit(kbase k, uint64_t va, unsigned req,
                    struct kbase_syncobj *o,
                    int32_t *handles, unsigned num_handles)
{
        struct util_dynarray buf;
        util_dynarray_init(&buf, NULL);
        uint8_t (*old_access)[KBASE_SLOT_COUNT] = NULL;
        base_va *extres = NULL;
        struct kbase_fence *pending_fence = NULL;
        unsigned *references = NULL;
        unsigned nr = 0, extres_count = 0;
        bool held_bo_refs = false;
        uint64_t sequence = 0;
        unsigned slot = (req & PANFROST_JD_REQ_FS) ? 0 : 1;
        unsigned old_last = 0;
        uint64_t old_last_sequence = 0;
        int result = -1, saved_errno = EINVAL;

        if ((!handles && num_handles) || num_handles > UINT16_MAX || !va ||
            (req & ~PANFROST_JD_REQ_FS) ||
            (!!k->bo_retain != !!k->bo_release)) {
                errno = EINVAL;
                return -1;
        }

        pthread_mutex_lock(&k->handle_lock);
        if (k->uk106_closing) {
                pthread_mutex_unlock(&k->handle_lock);
                errno = ESHUTDOWN;
                return -1;
        }
        ++k->uk106_active_submit;
        pthread_mutex_unlock(&k->handle_lock);

        if (num_handles) {
                void *copy = util_dynarray_resize(&buf, int32_t, num_handles);
                old_access = calloc(num_handles, sizeof(*old_access));
                extres = calloc(num_handles, sizeof(*extres));
                if (!copy || !old_access || !extres) {
                        saved_errno = ENOMEM;
                        goto cleanup_unlocked;
                }
                memcpy(copy, handles, num_handles * sizeof(*handles));
        }

        if (o) {
                /* No allocation may fail after the kernel accepts this job. */
                pending_fence = calloc(1, sizeof(*pending_fence));
                if (!pending_fence) {
                        saved_errno = ENOMEM;
                        goto cleanup_unlocked;
                }
        }

        /* Atom-pool waits may retire BOs and invoke driver release hooks.
         * Reserve before queue_lock so no callback runs under that lock. */
        if (!kbase_uk106_reserve_atom(k, &nr, &sequence)) {
                saved_errno = errno;
                goto cleanup_unlocked;
        }
        pthread_mutex_lock(&k->queue_lock);

        struct base_jd_atom_v2 atom = {
                .jc = va,
                .atom_number = nr,
                .udata.blob[0] = sequence,
        };

        pthread_mutex_lock(&k->handle_lock);
        unsigned bo_count = util_dynarray_num_elements(&k->gem_handles,
                                                       kbase_handle);
        kbase_handle *bos = util_dynarray_begin(&k->gem_handles);
        if (k->uk106_closing || p_atomic_read(&k->uk106_error)) {
                saved_errno = k->uk106_closing ? ESHUTDOWN : kbase_uk106_errno(k);
                goto reject_reserved;
        }
        references = bo_count ? calloc(bo_count, sizeof(*references)) : NULL;
        if (bo_count && !references) {
                saved_errno = ENOMEM;
                goto reject_reserved;
        }

        for (unsigned i = 0; i < num_handles; ++i) {
                int32_t h = handles[i];
                if (h < 0 || (unsigned)h >= bo_count || bos[h].fd < -1) {
                        saved_errno = EINVAL;
                        goto reject_reserved;
                }
                if (++references[h] > 255u - bos[h].use_count) {
                        saved_errno = EOVERFLOW;
                        goto reject_reserved;
                }
        }

        /* The batch still owns every BO here. Retaining is an infallible
         * atomic ref increment; releasing may free and is always outside
         * queue/handle/event locks. No allocation follows kernel acceptance. */
        if (k->bo_retain) {
                for (unsigned i = 0; i < num_handles; ++i)
                        k->bo_retain(k->bo_ref_data, handles[i]);
                held_bo_refs = true;
        }

        /* A per-slot DATA dependency chain covers all earlier BO accesses.
         * Atom IDs are reusable handles, so recency is not inferred from IDs.
         */
        for (unsigned s = 0; s < KBASE_SLOT_COUNT; ++s) {
                unsigned dep = k->uk106_last_slot[s];
                if (dep && dep != nr && k->uk106_atom_busy[dep]) {
                        atom.pre_dep[s].atom_id = dep;
                        atom.pre_dep[s].dependency_type = BASE_JD_DEP_TYPE_DATA;
                }
        }

        old_last = k->uk106_last_slot[slot];
        if (old_last)
                old_last_sequence = k->uk106_atom_sequence[old_last];

        for (unsigned i = 0; i < num_handles; ++i) {
                int32_t h = handles[i];
                memcpy(old_access[i], bos[h].last_access, sizeof(old_access[i]));
                bos[h].last_access[slot] = nr;
                ++bos[h].use_count;
                if (bos[h].fd >= 0 && references[h]) {
                        /* Access type is not retained by this Panfork BO API;
                         * exclusive is conservative for imported writable BOs.
                         */
                        extres[extres_count++] = bos[h].va |
                                                   BASE_EXT_RES_ACCESS_EXCLUSIVE;
                        references[h] = 0;
                }
        }

        k->atom_bos[nr] = buf;
        memset(&buf, 0, sizeof(buf));
        k->uk106_last_slot[slot] = nr;
        pthread_mutex_unlock(&k->handle_lock);

        if (extres_count) {
                atom.core_req |= BASE_JD_REQ_EXTERNAL_RESOURCES;
                atom.nr_extres = extres_count;
                atom.extres_list = (uintptr_t)extres;
        }
        atom.core_req |= req & PANFROST_JD_REQ_FS ? BASE_JD_REQ_FS :
                                                  BASE_JD_REQ_CS | BASE_JD_REQ_T;

        struct kbase_ioctl_job_submit submit = {
                .nr_atoms = 1,
                .stride = sizeof(atom),
                .addr = (uintptr_t)&atom,
        };
        int ret = kbase_ioctl(k->fd, KBASE_IOCTL_JOB_SUBMIT, &submit);
        saved_errno = errno;

        if (ret < 0) {
                pthread_mutex_lock(&k->handle_lock);
                /* BO allocation/import may have grown this array meanwhile. */
                bos = util_dynarray_begin(&k->gem_handles);
                if (!k->uk106_atom_busy[nr] || k->uk106_atom_completed[nr] ||
                    k->uk106_atom_sequence[nr] != sequence) {
                        kbase_uk106_record_error(k, -EPROTO);
                        /* Unknown acceptance/retirement: never double-release
                         * potentially consumed references on a protocol fault. */
                        held_bo_refs = false;
                } else {
                        for (unsigned i = num_handles; i-- > 0;) {
                                int32_t h = handles[i];
                                if (bos[h].use_count)
                                        --bos[h].use_count;
                                memcpy(bos[h].last_access, old_access[i],
                                       sizeof(old_access[i]));
                        }
                        buf = k->atom_bos[nr];
                        memset(&k->atom_bos[nr], 0, sizeof(buf));
                        k->uk106_atom_busy[nr] = false;
                        k->uk106_atom_sequence[nr] = 0;
                        if (k->uk106_last_slot[slot] == nr) {
                                k->uk106_last_slot[slot] = old_last &&
                                    k->uk106_atom_busy[old_last] &&
                                    k->uk106_atom_sequence[old_last] == old_last_sequence ?
                                    old_last : 0;
                        }
                }
                pthread_mutex_unlock(&k->handle_lock);
                goto cleanup_queued;
        }

        /* Register only after acceptance. Completion may already have arrived;
         * event_slots[nr].last still proves that exact submitted sequence.
         */
        if (o) {
                bool found = false;
                list_for_each_entry(struct kbase_fence, fence, &o->fences, link) {
                        if (fence->slot == nr) {
                                if (sequence > fence->value)
                                        fence->value = sequence;
                                found = true;
                                break;
                        }
                }
                if (!found) {
                        pending_fence->slot = nr;
                        pending_fence->value = sequence;
                        list_add(&pending_fence->link, &o->fences);
                        pending_fence = NULL;
                }
        }
        result = nr;
        goto cleanup_queued;

reject_reserved:
        k->uk106_atom_busy[nr] = false;
        k->uk106_atom_sequence[nr] = 0;
        pthread_mutex_unlock(&k->handle_lock);
cleanup_queued:
        pthread_mutex_unlock(&k->queue_lock);
cleanup_unlocked:
        if (result < 0 && held_bo_refs)
                util_dynarray_foreach(&buf, int32_t, h)
                        k->bo_release(k->bo_ref_data, *h);
        free(references);
        free(pending_fence);
        free(extres);
        free(old_access);
        util_dynarray_fini(&buf);
        pthread_mutex_lock(&k->handle_lock);
        --k->uk106_active_submit;
        pthread_cond_broadcast(&k->uk106_retire_cnd);
        pthread_mutex_unlock(&k->handle_lock);
        if (result < 0)
                errno = saved_errno;
        return result;
}
#endif
'''


def _function_bounds(text: str, signature: str) -> tuple[int, int, int]:
    start = text.find(signature)
    if start < 0:
        raise ValueError(f"missing exact function signature: {signature}")
    opening = text.find("{", start + len(signature))
    if opening < 0:
        raise ValueError("missing function opening brace")
    # Existing target functions contain no braces in string literals. This
    # scanner is sufficient for the pinned source and checked by tests.
    depth = 1
    end = opening + 1
    while depth and end < len(text):
        if text[end] == "{":
            depth += 1
        elif text[end] == "}":
            depth -= 1
        end += 1
    if depth:
        raise ValueError("unbalanced target function")
    return start, opening, end


def _guard_function(text: str, signature: str, uk_body: str) -> str:
    _, opening, end = _function_bounds(text, signature)
    old_body = text[opening + 1:end - 1]
    replacement = "{\n#if PAN_BASE_UK106\n" + uk_body + "\n#else\n" + old_body + "\n#endif\n}"
    return text[:opening] + replacement + text[end:]


def transform(text: str) -> str:
    if "kbase_uk106_reserve_atom" in text:
        raise ValueError("UK10.6 JM transform was already applied")
    signature = "static struct kbase_syncobj *\nkbase_syncobj_create(kbase k)"
    start, _, _ = _function_bounds(text, signature)
    text = text[:start] + ERROR_HELPERS + "\n" + text[start:]
    for signature, body in [
        (signature, SYNC_CREATE_BODY),
        ("static void\nkbase_syncobj_destroy(kbase k, struct kbase_syncobj *o)", SYNC_DESTROY_BODY),
        ("static struct kbase_syncobj *\nkbase_syncobj_dup(kbase k, struct kbase_syncobj *o)", SYNC_DUP_BODY),
        ("static void\nkbase_syncobj_update(kbase k, struct kbase_syncobj *o)", SYNC_UPDATE_BODY),
        ("static bool\nkbase_syncobj_wait(kbase k, struct kbase_syncobj *o)", SYNC_WAIT_BODY),
    ]:
        text = _guard_function(text, signature, body)
    text = _guard_function(text, "static bool\nkbase_handle_events(kbase k)", EVENT_BODY)
    signature = "static int\nkbase_submit(kbase k, uint64_t va, unsigned req,"
    start, _, _ = _function_bounds(text, signature)
    text = text[:start] + RESERVE_AND_SUBMIT + "\n" + text[start:]
    text = _guard_function(text, signature,
        "        return kbase_uk106_submit(k, va, req, o, handles, num_handles);\n")
    # Used only by the unchanged legacy/modern JM submit implementation.
    signature = "static uint8_t\nkbase_latest_slot(uint8_t a, uint8_t b, uint8_t newest)"
    start, _, end = _function_bounds(text, signature)
    text = text[:start] + "#if !PAN_BASE_UK106\n" + text[start:end] + "\n#endif" + text[end:]
    for signature in [
        "static void\nkbase_syncobj_add_fence(struct kbase_syncobj *o, unsigned slot, uint64_t value)",
        "static void\nkbase_syncobj_update_fence(struct kbase_syncobj *o, unsigned slot, uint64_t value)",
    ]:
        start, _, end = _function_bounds(text, signature)
        text = text[:start] + "#if !PAN_BASE_UK106\n" + text[start:end] + "\n#endif" + text[end:]
    return text
