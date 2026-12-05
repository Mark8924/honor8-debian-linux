/* SPDX-License-Identifier: GPL-2.0-or-later */
#pragma once
#include <glib.h>
#include <string.h>

typedef enum
{
  META_FRD_COPY_PROVIDER_MALI,
  META_FRD_COPY_PROVIDER_VIRPIPE,
} MetaFrdCopyProvider;

/* Classify the actual string. Host execution still needs independent proof. */
static inline gboolean
meta_frd_copy_provider_matches_renderer (MetaFrdCopyProvider provider,
                                        const char         *renderer)
{
  if (!renderer)
    return FALSE;
  if (provider == META_FRD_COPY_PROVIDER_VIRPIPE)
    return strcmp (renderer, "virgl (Mali-T880)") == 0;
  return provider == META_FRD_COPY_PROVIDER_MALI &&
         strstr (renderer, "Mali") != NULL;
}
