/* SPDX-License-Identifier: GPL-2.0-or-later */
#pragma once

#include <glib.h>

typedef struct _MetaFrdCopyBudget MetaFrdCopyBudget;

MetaFrdCopyBudget * meta_frd_copy_budget_new (guint max_buffers,
                                             gsize max_bytes);
MetaFrdCopyBudget * meta_frd_copy_budget_ref (MetaFrdCopyBudget *budget);
void meta_frd_copy_budget_unref (MetaFrdCopyBudget *budget);
gboolean meta_frd_copy_budget_reserve (MetaFrdCopyBudget *budget, gsize bytes);
void meta_frd_copy_budget_release (MetaFrdCopyBudget *budget, gsize bytes);
void meta_frd_copy_budget_snapshot (MetaFrdCopyBudget *budget,
                                    guint *buffers, gsize *bytes);
