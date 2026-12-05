"""UK106 BO ownership follows real accepted job/event sequences."""
def once(text, old, new):
    if text.count(old) != 1:
        raise ValueError('unexpected retirement edit: '+old[:100])
    return text.replace(old,new,1)

DISPATCH = r'''#if PAN_BASE_UK106
/* Never call a driver release hook while any event/handle/queue lock is held.
 * Event parsing only marks completion. Moving the existing array needs no
 * allocation, and makes atom ID reuse safe before callbacks finish. */
static void
kbase_uk106_dispatch_retired(kbase k)
{
        pthread_mutex_lock(&k->handle_lock);
        if (k->uk106_dispatch_stopped) {
                pthread_mutex_unlock(&k->handle_lock);
                return;
        }
        ++k->uk106_active_dispatch;
        pthread_mutex_unlock(&k->handle_lock);
        for (;;) {
                struct util_dynarray retired = {0};
                bool found = false;
                pthread_mutex_lock(&k->handle_lock);
                for (unsigned nr = 1; nr < 256; ++nr) {
                        if (!k->uk106_atom_completed[nr])
                                continue;
                        retired = k->atom_bos[nr];
                        memset(&k->atom_bos[nr], 0, sizeof(retired));
                        k->uk106_atom_completed[nr] = false;
                        k->uk106_atom_busy[nr] = false;
                        k->uk106_atom_sequence[nr] = 0;
                        found = true;
                        break;
                }
                pthread_mutex_unlock(&k->handle_lock);
                if (!found)
                        break;
                util_dynarray_foreach(&retired, int32_t, h)
                        k->bo_release(k->bo_ref_data, *h);
                util_dynarray_fini(&retired);
        }
        pthread_mutex_lock(&k->handle_lock);
        --k->uk106_active_dispatch;
        pthread_cond_broadcast(&k->uk106_retire_cnd);
        pthread_mutex_unlock(&k->handle_lock);
}

/* Ownership retirement differs from execution success: a terminal GPU-fault
 * event releases that job's references but never makes a pipe fence succeed.
 * Missing/malformed events retain references, including during device close. */
static bool
kbase_uk106_wait_idle(kbase k, uint64_t timeout_ns)
{
        struct kbase_wait_ctx wait = kbase_wait_init_timeout(k, timeout_ns);
        bool idle = false;
        for (;;) {
                idle = true;
                pthread_mutex_lock(&k->handle_lock);
                for (unsigned nr = 1; nr < 256; ++nr)
                        if (k->uk106_atom_busy[nr] && !k->uk106_atom_completed[nr]) {
                                idle = false;
                                break;
                        }
                pthread_mutex_unlock(&k->handle_lock);
                if (idle || p_atomic_read(&k->uk106_error))
                        break;
                if (!kbase_wait_for_event(&wait)) {
                        /* A fault event can retire the last job while making
                         * handle_events report execution failure. Recheck the
                         * ownership predicate once, without inventing events. */
                        pthread_mutex_lock(&k->handle_lock);
                        idle = true;
                        for (unsigned nr = 1; nr < 256; ++nr)
                                if (k->uk106_atom_busy[nr] && !k->uk106_atom_completed[nr])
                                        idle = false;
                        pthread_mutex_unlock(&k->handle_lock);
                        break;
                }
        }
        kbase_wait_fini(wait);
        if (!idle)
                errno = p_atomic_read(&k->uk106_error) ? kbase_uk106_errno(k) :
                        (wait.error ? wait.error : ETIMEDOUT);
        return idle;
}

/* Screen teardown is synchronous. First close submission admission and drain
 * already-entered submit calls; then observe actual GPU retirement. Finally
 * stop new dispatch entries and wait for callbacks whose arrays were already
 * moved out of the atom table. A false GPU result may quarantine backing, but
 * must never return while an internal callback can still access this device.
 * The Mesa caller still owns the ordinary screen/context lifetime contract:
 * no API call may newly enter after its final screen reference is released. */
static bool
kbase_uk106_close_idle(kbase k)
{
        int error = 0;
        pthread_mutex_lock(&k->handle_lock);
        k->uk106_closing = true;
        while (k->uk106_active_submit) {
                int ret = pthread_cond_wait(&k->uk106_retire_cnd, &k->handle_lock);
                if (ret) {
                        error = ret;
                        /* Preserve lifetime even if a host condition wait
                         * unexpectedly fails. Do not hold the mutex while
                         * polling the active caller's real exit. */
                        pthread_mutex_unlock(&k->handle_lock);
                        struct timespec pause = { .tv_nsec = 1000000 };
                        nanosleep(&pause, NULL);
                        pthread_mutex_lock(&k->handle_lock);
                }
        }
        pthread_mutex_unlock(&k->handle_lock);
        bool idle = kbase_uk106_wait_idle(k, UINT64_MAX);
        int idle_error = idle ? 0 : errno;
        pthread_mutex_lock(&k->handle_lock);
        k->uk106_dispatch_stopped = true;
        while (k->uk106_active_dispatch) {
                int ret = pthread_cond_wait(&k->uk106_retire_cnd, &k->handle_lock);
                if (ret) {
                        error = ret;
                        pthread_mutex_unlock(&k->handle_lock);
                        struct timespec pause = { .tv_nsec = 1000000 };
                        nanosleep(&pause, NULL);
                        pthread_mutex_lock(&k->handle_lock);
                }
        }
        pthread_mutex_unlock(&k->handle_lock);
        if (!idle || error)
                errno = idle_error ? idle_error : error;
        return idle && !error;
}
#endif

'''

BO_HOOKS = r'''/* The caller's batch reference keeps this stable-array entry alive while
 * a submit acquires its independent per-job owning reference. */
void
panfrost_bo_job_retain(void *data, int32_t handle)
{
        struct panfrost_device *dev = data;
        struct panfrost_bo *bo = pan_lookup_bo_existing(dev, handle);
        assert(bo && bo->dev == dev && p_atomic_read(&bo->refcnt) > 0);
        panfrost_bo_reference(bo);
}

void
panfrost_bo_job_release(void *data, int32_t handle)
{
        struct panfrost_device *dev = data;
        struct panfrost_bo *bo = pan_lookup_bo_existing(dev, handle);
        assert(bo && bo->dev == dev);
        panfrost_bo_unreference(bo);
}

'''

def transform(edits, upstream):
    p='src/panfrost/base/pan_base.h';t=edits[p]
    t=once(t,'        bool uk106_atom_busy[256];',
        '        bool uk106_atom_busy[256];\n        bool uk106_atom_completed[256];')
    t=once(t,'        int uk106_error;',
        '''        int uk106_error;
        void *bo_ref_data;
        void (*bo_retain)(void *data, int32_t handle);
        void (*bo_release)(void *data, int32_t handle);
        void (*dispatch_retired)(kbase k);
        bool (*wait_idle)(kbase k, uint64_t timeout_ns);
        bool (*close_idle)(kbase k);
        bool uk106_closing;
        bool uk106_dispatch_stopped;
        unsigned uk106_active_submit;
        unsigned uk106_active_dispatch;
        pthread_cond_t uk106_retire_cnd;''')
    # kbase typedef is already in scope at struct kbase_'s declaration.
    edits[p]=t
    p='src/panfrost/base/pan_vX_base.c';t=edits[p]
    t=once(t,'static struct kbase_syncobj *\nkbase_syncobj_create(kbase k)',
             DISPATCH+'static struct kbase_syncobj *\nkbase_syncobj_create(kbase k)')
    t=once(t,'        k->syncobj_wait_timeout = kbase_syncobj_wait_timeout;',
        '''        k->syncobj_wait_timeout = kbase_syncobj_wait_timeout;
        k->dispatch_retired = kbase_uk106_dispatch_retired;
        k->wait_idle = kbase_uk106_wait_idle;
        k->close_idle = kbase_uk106_close_idle;''')
    t=once(t,'        pthread_cond_init(&k->event_cnd, &attr);',
        '''        pthread_cond_init(&k->event_cnd, &attr);
#if PAN_BASE_UK106
        pthread_cond_init(&k->uk106_retire_cnd, &attr);
#endif''')
    t=once(t,'        pthread_mutex_destroy(&k->handle_lock);',
        '''#if PAN_BASE_UK106
        pthread_cond_destroy(&k->uk106_retire_cnd);
#endif
        pthread_mutex_destroy(&k->handle_lock);''')
    edits[p]=t
    p='src/panfrost/base/pan_base.c';t=edits[p]
    t=once(t,'''        } else if (ctx.has_cnd_lock) {
                pthread_mutex_unlock(&k->event_cnd_lock);
        }
}''', '''        } else if (ctx.has_cnd_lock) {
                pthread_mutex_unlock(&k->event_cnd_lock);
        }
        if (k->dispatch_retired)
                k->dispatch_retired(k);
}''')
    t=once(t,'''                pthread_mutex_unlock(&k->event_read_lock);
                kbase_wait_signal(k);
        }
}

bool
kbase_poll_fd_until''', '''                pthread_mutex_unlock(&k->event_read_lock);
                kbase_wait_signal(k);
                if (k->dispatch_retired)
                        k->dispatch_retired(k);
        }
}

bool
kbase_poll_fd_until''')
    edits[p]=t
    p='src/panfrost/lib/pan_bo.c';t=edits[p]
    t=once(t,'''        if (dev->kbase) {
                /* Assume that all queues are using this BO,''',
        '''        if (dev->kbase && !dev->mali.uk106) {
                /* Assume that all queues are using this BO,''')
    t=once(t,'struct panfrost_bo *\npanfrost_bo_import(',BO_HOOKS+'struct panfrost_bo *\npanfrost_bo_import(')
    edits[p]=t
    p='src/panfrost/lib/pan_bo.h';t=(upstream/p).read_text()
    t=once(t,'#endif /* __PAN_BO_H__ */',
        '''void panfrost_bo_job_retain(void *data, int32_t handle);
void panfrost_bo_job_release(void *data, int32_t handle);

#endif /* __PAN_BO_H__ */''')
    edits[p]=t
    p='src/panfrost/lib/pan_props.c';t=edits[p]
    t=once(t,'''        /* Initialize pandecode before we start allocating */''',
        '''        if (dev->kbase && dev->mali.uk106) {
                dev->mali.bo_ref_data = dev;
                dev->mali.bo_retain = panfrost_bo_job_retain;
                dev->mali.bo_release = panfrost_bo_job_release;
        }

        /* Initialize pandecode before we start allocating */''')
    t=once(t,'''        if (dev->model) {
                pthread_mutex_destroy(&dev->submit_lock);''',
        '''        if (dev->model) {
                if (dev->kbase && dev->mali.uk106 &&
                    !dev->mali.close_idle(&dev->mali)) {
                        /* Fail closed: do not recycle mappings, close this
                         * context or destroy BO ownership on an unobserved
                         * completion. Quarantine survives until process exit;
                         * kernel fault/reset retirement remains independent. */
                        fprintf(stderr, "UK106 device close retains unretired GPU BOs: %s\\n",
                                strerror(errno));
                        return;
                }
                pthread_mutex_destroy(&dev->submit_lock);''')
    edits[p]=t
