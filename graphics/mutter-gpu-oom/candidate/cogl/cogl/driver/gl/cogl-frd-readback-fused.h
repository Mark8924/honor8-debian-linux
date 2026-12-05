/* SPDX-License-Identifier: MIT */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Byte-exact Cogl RGBA8888[_PRE] -> BGRX8888 conversion, with optional
 * orientation. BGRX has no alpha: the real generic converter therefore does
 * no (un)premultiplication and its real packer writes X=255, for ALL alpha.
 *
 * Caller proves the exact formats, exclusively owns both CPU mappings and
 * keeps their storage alive throughout this call. This is not a PBO offset,
 * DMA-BUF exporter or scanout-completion operation. Invalid inputs are rejected
 * before the first destination write. Full stride*height extents are required
 * because matching the old final whole-row flip also swaps padding bytes.
 */
#ifndef COGL_FRD_FUSED_LITTLE_ENDIAN
# if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
#  define COGL_FRD_FUSED_LITTLE_ENDIAN 1
# else
#  define COGL_FRD_FUSED_LITTLE_ENDIAN 0
# endif
#endif

#define COGL_FRD_FUSED_MAX_BYTES ((size_t) 8 * 1024 * 1024)

static inline bool
cogl_frd_copy_rgba8888_to_bgrx8888 (const uint8_t *src,
                                   size_t src_size,
                                   size_t src_stride,
                                   uint8_t *dst,
                                   size_t dst_size,
                                   size_t dst_stride,
                                   size_t width,
                                   size_t height,
                                   bool flip_y)
{
  size_t row_bytes, src_extent, dst_extent;
  uintptr_t src_address, dst_address;

  if (!COGL_FRD_FUSED_LITTLE_ENDIAN || !src || !dst ||
      !width || !height || width > SIZE_MAX / 4 ||
      src_size > COGL_FRD_FUSED_MAX_BYTES ||
      dst_size > COGL_FRD_FUSED_MAX_BYTES)
    return false;
  row_bytes = width * 4;
  if (src_stride < row_bytes || dst_stride < row_bytes ||
      height > SIZE_MAX / src_stride || height > SIZE_MAX / dst_stride)
    return false;
  src_extent = src_stride * height;
  dst_extent = dst_stride * height;
  if (src_extent > src_size || dst_extent > dst_size)
    return false;

  src_address = (uintptr_t) src;
  dst_address = (uintptr_t) dst;
  if (src_address > UINTPTR_MAX - src_extent ||
      dst_address > UINTPTR_MAX - dst_extent ||
      (src_address < dst_address + dst_extent &&
       dst_address < src_address + src_extent))
    return false;

  for (size_t y = 0; y < height; y++)
    {
      const uint8_t *restrict in = src + y * src_stride;
      uint8_t *restrict out = dst + (flip_y ? height - 1 - y : y) * dst_stride;
      for (size_t x = 0; x < width; x++)
        {
          out[x * 4 + 0] = in[x * 4 + 2];
          out[x * 4 + 1] = in[x * 4 + 1];
          out[x * 4 + 2] = in[x * 4 + 0];
          out[x * 4 + 3] = 255;
        }
    }

  /* The original generic conversion leaves padding untouched; its following
   * whole-row Y flip swaps that old padding. Preserve that exact byte result.
   * The center row and no-flip case keep their original padding.
   */
  if (flip_y && dst_stride != row_bytes)
    for (size_t y = 0; y < height / 2; y++)
      for (size_t x = row_bytes; x < dst_stride; x++)
        {
          uint8_t value = dst[y * dst_stride + x];
          dst[y * dst_stride + x] = dst[(height - 1 - y) * dst_stride + x];
          dst[(height - 1 - y) * dst_stride + x] = value;
        }
  return true;
}
