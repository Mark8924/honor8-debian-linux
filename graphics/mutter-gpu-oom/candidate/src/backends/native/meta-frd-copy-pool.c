/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "config.h"

#include "backends/native/meta-frd-copy-pool.h"

#include <drm_fourcc.h>

#include "backends/native/meta-device-pool.h"
#include "backends/native/meta-drm-buffer-dumb.h"
#include "backends/native/meta-drm-buffer-private.h"
#include "backends/native/meta-frd-copy-budget.h"

#define COPY_POOL_SLOTS 4
#define COPY_POOL_MAX_BYTES (32 * 1024 * 1024)

typedef struct
{
  MetaDrmBuffer *backing;
  gboolean in_use;
  gsize bytes;
} CopySlot;

struct _MetaFrdCopyPool
{
  gatomicrefcount references;
  GMutex mutex;
  MetaFrdCopyBudget *budget;
  MetaDeviceFile *device_file;
  CopySlot slots[COPY_POOL_SLOTS];
  guint created;
  guint64 reused;
};

typedef struct
{
  MetaDrmBuffer parent;
  MetaFrdCopyPool *pool;
  MetaDrmBuffer *backing;
  guint slot;
} MetaFrdCopyBuffer;

typedef struct
{
  MetaDrmBufferClass parent_class;
} MetaFrdCopyBufferClass;

static GType meta_frd_copy_buffer_get_type (void);

G_DEFINE_TYPE (MetaFrdCopyBuffer, meta_frd_copy_buffer, META_TYPE_DRM_BUFFER)

static MetaDrmBuffer *
get_backing (MetaDrmBuffer *buffer)
{
  return ((MetaFrdCopyBuffer *) buffer)->backing;
}

static int
copy_buffer_export_fd (MetaDrmBuffer *buffer,
                        GError       **error)
{
  return meta_drm_buffer_export_fd (get_backing (buffer), error);
}

static int
copy_buffer_export_fd_for_plane (MetaDrmBuffer *buffer,
                                  int            plane,
                                  GError       **error)
{
  return meta_drm_buffer_export_fd_for_plane (get_backing (buffer), plane, error);
}

static gboolean
copy_buffer_ensure_fb_id (MetaDrmBuffer *buffer,
                           GError       **error)
{
  return meta_drm_buffer_ensure_fb_id (get_backing (buffer), error);
}

#define DELEGATE_GETTER(type, name) \
  static type copy_buffer_get_##name (MetaDrmBuffer *buffer) \
  { return meta_drm_buffer_get_##name (get_backing (buffer)); }

DELEGATE_GETTER (uint32_t, fb_id)
DELEGATE_GETTER (uint32_t, handle)
DELEGATE_GETTER (int, width)
DELEGATE_GETTER (int, height)
DELEGATE_GETTER (int, n_planes)
DELEGATE_GETTER (int, stride)
DELEGATE_GETTER (int, bpp)
DELEGATE_GETTER (uint32_t, format)
DELEGATE_GETTER (uint64_t, modifier)

#undef DELEGATE_GETTER

static int
copy_buffer_get_stride_for_plane (MetaDrmBuffer *buffer,
                                   int            plane)
{
  return meta_drm_buffer_get_stride_for_plane (get_backing (buffer), plane);
}

static int
copy_buffer_get_offset_for_plane (MetaDrmBuffer *buffer,
                                   int            plane)
{
  return meta_drm_buffer_get_offset_for_plane (get_backing (buffer), plane);
}

static void
meta_frd_copy_buffer_finalize (GObject *object)
{
  MetaFrdCopyBuffer *lease = (MetaFrdCopyBuffer *) object;
  MetaFrdCopyPool *pool = g_steal_pointer (&lease->pool);
  guint slot = lease->slot;

  /* No frame, pending update or scanout holder can retain this lease now.
   * The backing object stays owned by the pool; only this slot becomes idle.
   * Drop object references outside the pool lock to avoid callback lock cycles.
   */
  g_clear_object (&lease->backing);
  g_mutex_lock (&pool->mutex);
  g_assert (slot < COPY_POOL_SLOTS && pool->slots[slot].in_use);
  g_assert (pool->slots[slot].backing != NULL);
  pool->slots[slot].in_use = FALSE;
  g_mutex_unlock (&pool->mutex);
  meta_frd_copy_pool_unref (pool);

  /* The lease never owns a private FB ID. The parent releases only its
   * independently acquired device-file reference, not the backing FB ID.
   */
  G_OBJECT_CLASS (meta_frd_copy_buffer_parent_class)->finalize (object);
}

static void
meta_frd_copy_buffer_class_init (MetaFrdCopyBufferClass *klass)
{
  MetaDrmBufferClass *buffer_class = META_DRM_BUFFER_CLASS (klass);

  G_OBJECT_CLASS (klass)->finalize = meta_frd_copy_buffer_finalize;
  buffer_class->export_fd = copy_buffer_export_fd;
  buffer_class->export_fd_for_plane = copy_buffer_export_fd_for_plane;
  buffer_class->ensure_fb_id = copy_buffer_ensure_fb_id;
  buffer_class->get_width = copy_buffer_get_width;
  buffer_class->get_height = copy_buffer_get_height;
  buffer_class->get_n_planes = copy_buffer_get_n_planes;
  buffer_class->get_stride = copy_buffer_get_stride;
  buffer_class->get_stride_for_plane = copy_buffer_get_stride_for_plane;
  buffer_class->get_bpp = copy_buffer_get_bpp;
  buffer_class->get_format = copy_buffer_get_format;
  buffer_class->get_offset_for_plane = copy_buffer_get_offset_for_plane;
  buffer_class->get_modifier = copy_buffer_get_modifier;
  buffer_class->get_fb_id = copy_buffer_get_fb_id;
  buffer_class->get_handle = copy_buffer_get_handle;
}

static void
meta_frd_copy_buffer_init (MetaFrdCopyBuffer *lease)
{
}

MetaFrdCopyPool *
meta_frd_copy_pool_new (void)
{
  MetaFrdCopyPool *pool = g_new0 (MetaFrdCopyPool, 1);

  g_atomic_ref_count_init (&pool->references);
  g_mutex_init (&pool->mutex);
  pool->budget = meta_frd_copy_budget_new (COPY_POOL_SLOTS,
                                          COPY_POOL_MAX_BYTES);
  return pool;
}

MetaFrdCopyPool *
meta_frd_copy_pool_ref (MetaFrdCopyPool *pool)
{
  g_atomic_ref_count_inc (&pool->references);
  return pool;
}

void
meta_frd_copy_pool_unref (MetaFrdCopyPool *pool)
{
  if (!g_atomic_ref_count_dec (&pool->references))
    return;

  for (guint i = 0; i < COPY_POOL_SLOTS; i++)
    {
      CopySlot *slot = &pool->slots[i];

      /* Acquisitions and leases own references to the pool. Therefore no
       * allocator or consumer remains when the last pool reference dies.
       */
      g_assert (!slot->in_use);
      g_clear_object (&slot->backing);
      if (slot->bytes)
        meta_frd_copy_budget_release (pool->budget, slot->bytes);
    }
  if (pool->device_file)
    meta_device_file_release (pool->device_file);
  meta_frd_copy_budget_unref (pool->budget);
  g_mutex_clear (&pool->mutex);
  g_free (pool);
}

MetaDrmBuffer *
meta_frd_copy_pool_acquire (MetaFrdCopyPool  *pool,
                            MetaRenderDevice *device,
                            int               width,
                            int               height,
                            GError          **error)
{
  const gsize bytes = ((gsize) 1080 * 4 + 63) / 64 * 64 * 1920;
  MetaDrmBuffer *backing;
  MetaFrdCopyBuffer *lease;
  guint slot_index;

  if (width != 1080 || height != 1920)
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                   "FRD copy pool only accepts the verified 1080x1920 mode");
      return NULL;
    }

  /* This temporary reference is transferred to the lease on success. It also
   * covers an allocator running outside the lock if the device drops its ref.
   */
  meta_frd_copy_pool_ref (pool);
  g_mutex_lock (&pool->mutex);
  if (!pool->device_file)
    {
      pool->device_file = meta_render_device_get_device_file (device);
      meta_device_file_acquire (pool->device_file);
    }
  else if (pool->device_file != meta_render_device_get_device_file (device))
    {
      g_mutex_unlock (&pool->mutex);
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                   "FRD copy pool belongs to a different DRM device file");
      meta_frd_copy_pool_unref (pool);
      return NULL;
    }
  for (slot_index = 0; slot_index < COPY_POOL_SLOTS; slot_index++)
    if (!pool->slots[slot_index].in_use)
      break;

  if (slot_index == COPY_POOL_SLOTS)
    {
      g_mutex_unlock (&pool->mutex);
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_NO_SPACE,
                   "FRD copy pool exhausted; no in-flight buffer reused");
      meta_frd_copy_pool_unref (pool);
      return NULL;
    }

  backing = pool->slots[slot_index].backing;
  if (!backing)
    {
      if (!meta_frd_copy_budget_reserve (pool->budget, bytes))
        {
          g_mutex_unlock (&pool->mutex);
          g_set_error (error, G_IO_ERROR, G_IO_ERROR_NO_SPACE,
                       "FRD copy pool exceeded its scanout memory bound");
          meta_frd_copy_pool_unref (pool);
          return NULL;
        }
      pool->slots[slot_index].bytes = bytes;
    }
  else
    pool->reused++;
  pool->slots[slot_index].in_use = TRUE;
  g_mutex_unlock (&pool->mutex);

  if (!backing)
    {
      /* DRM allocation/AddFB/mmap may block. Reserve the slot first, then do
       * all slow work without holding the pool mutex. No backing is published
       * until its complete size/format/stride contract has been checked.
       */
      backing = meta_render_device_allocate_dumb_buf (device, width, height,
                                                       DRM_FORMAT_XRGB8888,
                                                       error);
      if (!backing)
        goto allocation_failed;
      if (!META_IS_DRM_BUFFER_DUMB (backing) ||
          meta_drm_buffer_get_device_file (backing) != pool->device_file ||
          meta_drm_buffer_get_width (backing) != width ||
          meta_drm_buffer_get_height (backing) != height ||
          meta_drm_buffer_get_format (backing) != DRM_FORMAT_XRGB8888 ||
          (gsize) meta_drm_buffer_get_stride (backing) * height != bytes)
        {
          g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                       "FRD copy pool dumb buffer contract differs");
          g_object_unref (backing);
          goto allocation_failed;
        }

      g_mutex_lock (&pool->mutex);
      g_assert (pool->slots[slot_index].in_use);
      g_assert (!pool->slots[slot_index].backing);
      pool->slots[slot_index].backing = backing;
      pool->created++;
      g_mutex_unlock (&pool->mutex);
    }

  lease = g_object_new (meta_frd_copy_buffer_get_type (),
                         "device-file", meta_drm_buffer_get_device_file (backing),
                         "flags", META_DRM_BUFFER_FLAG_DISABLE_MODIFIERS,
                         NULL);
  lease->pool = pool;
  lease->backing = g_object_ref (backing);
  lease->slot = slot_index;
  return META_DRM_BUFFER (lease);

allocation_failed:
  g_mutex_lock (&pool->mutex);
  g_assert (pool->slots[slot_index].in_use);
  g_assert (!pool->slots[slot_index].backing);
  pool->slots[slot_index].in_use = FALSE;
  pool->slots[slot_index].bytes = 0;
  meta_frd_copy_budget_release (pool->budget, bytes);
  g_mutex_unlock (&pool->mutex);
  meta_frd_copy_pool_unref (pool);
  return NULL;
}

void *
meta_frd_copy_buffer_get_data (MetaDrmBuffer *buffer)
{
  g_return_val_if_fail (G_TYPE_CHECK_INSTANCE_TYPE (
                         buffer, meta_frd_copy_buffer_get_type ()), NULL);
  return meta_drm_buffer_dumb_get_data (
    META_DRM_BUFFER_DUMB (get_backing (buffer)));
}

void
meta_frd_copy_pool_snapshot (MetaFrdCopyPool         *pool,
                              MetaFrdCopyPoolSnapshot *snapshot)
{
  g_mutex_lock (&pool->mutex);
  *snapshot = (MetaFrdCopyPoolSnapshot) {
    .created = pool->created,
    .reused = pool->reused,
  };
  for (guint i = 0; i < COPY_POOL_SLOTS; i++)
    if (pool->slots[i].in_use)
      snapshot->in_use++;
  meta_frd_copy_budget_snapshot (pool->budget,
                                 &snapshot->reserved_buffers,
                                 &snapshot->reserved_bytes);
  g_mutex_unlock (&pool->mutex);
}
