/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "meta-frd-copy-budget.h"

struct _MetaFrdCopyBudget
{
  gatomicrefcount references;
  GMutex mutex;
  guint max_buffers, buffers;
  gsize max_bytes, bytes;
};

MetaFrdCopyBudget *
meta_frd_copy_budget_new (guint max_buffers, gsize max_bytes)
{
  MetaFrdCopyBudget *budget = g_new0 (MetaFrdCopyBudget, 1);
  g_atomic_ref_count_init (&budget->references);
  g_mutex_init (&budget->mutex);
  budget->max_buffers = max_buffers;
  budget->max_bytes = max_bytes;
  return budget;
}

MetaFrdCopyBudget *
meta_frd_copy_budget_ref (MetaFrdCopyBudget *budget)
{
  g_atomic_ref_count_inc (&budget->references);
  return budget;
}

void
meta_frd_copy_budget_unref (MetaFrdCopyBudget *budget)
{
  if (g_atomic_ref_count_dec (&budget->references))
    {
      g_assert (budget->buffers == 0 && budget->bytes == 0);
      g_mutex_clear (&budget->mutex);
      g_free (budget);
    }
}

gboolean
meta_frd_copy_budget_reserve (MetaFrdCopyBudget *budget, gsize bytes)
{
  gboolean acquired = FALSE;
  g_mutex_lock (&budget->mutex);
  if (bytes > 0 && budget->buffers < budget->max_buffers &&
      bytes <= budget->max_bytes - budget->bytes)
    {
      budget->buffers++;
      budget->bytes += bytes;
      acquired = TRUE;
    }
  g_mutex_unlock (&budget->mutex);
  return acquired;
}

void
meta_frd_copy_budget_release (MetaFrdCopyBudget *budget, gsize bytes)
{
  g_mutex_lock (&budget->mutex);
  g_assert (budget->buffers > 0 && bytes > 0 && bytes <= budget->bytes);
  budget->buffers--;
  budget->bytes -= bytes;
  g_mutex_unlock (&budget->mutex);
}

void
meta_frd_copy_budget_snapshot (MetaFrdCopyBudget *budget,
                               guint *buffers, gsize *bytes)
{
  g_mutex_lock (&budget->mutex);
  *buffers = budget->buffers;
  *bytes = budget->bytes;
  g_mutex_unlock (&budget->mutex);
}
