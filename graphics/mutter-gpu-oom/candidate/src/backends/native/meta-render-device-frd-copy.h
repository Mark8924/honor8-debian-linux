/* SPDX-License-Identifier: GPL-2.0-or-later */
#pragma once

#include "backends/native/meta-render-device-private.h"
#include "backends/native/meta-frd-copy-provider.h"

#define META_TYPE_RENDER_DEVICE_FRD_COPY (meta_render_device_frd_copy_get_type ())
G_DECLARE_FINAL_TYPE (MetaRenderDeviceFrdCopy, meta_render_device_frd_copy,
                      META, RENDER_DEVICE_FRD_COPY, MetaRenderDevice)

MetaRenderDeviceFrdCopy * meta_render_device_frd_copy_new (MetaBackend *backend,
                                                          MetaDeviceFile *file,
                                                          GError **error);
MetaDrmBuffer * meta_render_device_frd_copy_allocate (MetaRenderDeviceFrdCopy *device,
                                                     int width, int height,
                                                     GError **error);
gboolean meta_render_device_frd_copy_uses_virpipe (MetaRenderDeviceFrdCopy *device);
gboolean meta_render_device_frd_copy_matches_renderer (MetaRenderDeviceFrdCopy *device,
                                                       const char *renderer);
