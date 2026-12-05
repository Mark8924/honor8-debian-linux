/* SPDX-License-Identifier: GPL-2.0-or-later */
#pragma once

#include "backends/native/meta-drm-buffer.h"
#include "backends/native/meta-render-device-private.h"

typedef struct _MetaFrdCopyPool MetaFrdCopyPool;

typedef struct
{
  guint created;
  guint64 reused;
  guint in_use;
  guint reserved_buffers;
  gsize reserved_bytes;
} MetaFrdCopyPoolSnapshot;

MetaFrdCopyPool * meta_frd_copy_pool_new (void);
MetaFrdCopyPool * meta_frd_copy_pool_ref (MetaFrdCopyPool *pool);
void meta_frd_copy_pool_unref (MetaFrdCopyPool *pool);

/* The returned object is a lease, not the pool's backing dumb buffer. All
 * frame/KMS users retain the lease through the existing MetaDrmBuffer API.
 * Its finalization is the only operation which makes the slot available.
 */
MetaDrmBuffer * meta_frd_copy_pool_acquire (MetaFrdCopyPool  *pool,
                                         MetaRenderDevice *device,
                                         int               width,
                                         int               height,
                                         GError          **error);

void * meta_frd_copy_buffer_get_data (MetaDrmBuffer *buffer);

void meta_frd_copy_pool_snapshot (MetaFrdCopyPool         *pool,
                                  MetaFrdCopyPoolSnapshot *snapshot);
