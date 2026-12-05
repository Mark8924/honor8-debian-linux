/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "config.h"
#include "backends/native/meta-render-device-frd-copy.h"

#include <drm_fourcc.h>
#include <string.h>
#include <xf86drm.h>

#include "backends/meta-backend-private.h"
#include "backends/native/meta-drm-buffer-dumb.h"
#include "backends/native/meta-frd-copy-pool.h"

struct _MetaRenderDeviceFrdCopy
{
  MetaRenderDevice parent;
  MetaFrdCopyPool *pool;
  MetaFrdCopyProvider provider;
};

G_DEFINE_TYPE (MetaRenderDeviceFrdCopy, meta_render_device_frd_copy,
               META_TYPE_RENDER_DEVICE)

gboolean
meta_render_device_frd_copy_uses_virpipe (MetaRenderDeviceFrdCopy *device)
{
  return device->provider == META_FRD_COPY_PROVIDER_VIRPIPE;
}

gboolean
meta_render_device_frd_copy_matches_renderer (MetaRenderDeviceFrdCopy *device,
                                             const char              *renderer)
{
  return meta_frd_copy_provider_matches_renderer (device->provider, renderer);
}

static gboolean
virpipe_environment_is_explicit (GError **error)
{
  const char *forbidden[] = {
    "LD_AUDIT", "LIBEGL", "LIBGLESV2",
    "HYBRIS_LD_LIBRARY_PATH", "HYBRIS_LINKER_DIR", "HYBRIS_EGLPLATFORM",
    "ANDROID_ROOT", "ANDROID_DATA", "MESA_GL_VERSION_OVERRIDE",
    "MESA_GLES_VERSION_OVERRIDE", "MESA_GLSL_VERSION_OVERRIDE", NULL
  };
  const char *preload = g_getenv ("LD_PRELOAD");

  /* The Shell wrapper hash-pins this public child-environment sanitizer.
   * It is not an Android loader or the renderer host's TLS guard. Standalone
   * diagnostics use no preload; every other value, including lists, fails. */
  if (preload &&
      strcmp (preload, "/opt/frd-gnome-launch-env-v4/lib/libfrd-launch-environment.so.1") != 0)
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                   "FRD virpipe copy accepts only the exact reviewed Shell sanitizer preload");
      return FALSE;
    }
  for (unsigned i = 0; forbidden[i]; i++)
    if (g_getenv (forbidden[i]))
      {
        g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                     "FRD virpipe copy forbids compositor loader/version override %s",
                     forbidden[i]);
        return FALSE;
      }
  if (g_strcmp0 (g_getenv ("GALLIUM_DRIVER"), "virpipe") != 0 ||
      g_strcmp0 (g_getenv ("COGL_DRIVER"), "gles2") != 0 ||
      g_strcmp0 (g_getenv ("LIBGL_ALWAYS_SOFTWARE"), "1") != 0 ||
      g_strcmp0 (g_getenv ("VTEST_SOCKET_NAME"), "/run/frd-virgl/socket") != 0 ||
      g_strcmp0 (g_getenv ("__EGL_VENDOR_LIBRARY_FILENAMES"),
                 "/usr/share/glvnd/egl_vendor.d/50_mesa.json") != 0)
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                   "FRD virpipe copy requires the explicit standard-Mesa GLES/vtest environment");
      return FALSE;
    }
  return TRUE;
}

static EGLDisplay
create_egl_display (MetaRenderDevice *device, GError **error)
{
  MetaEgl *egl = meta_backend_get_egl (meta_render_device_get_backend (device));
  EGLDisplay display;
  gboolean virpipe = meta_render_device_frd_copy_uses_virpipe (
    META_RENDER_DEVICE_FRD_COPY (device));

  if (virpipe && !virpipe_environment_is_explicit (error))
    return EGL_NO_DISPLAY;

  /* The selected provider uses its actual surfaceless frontend, never GBM. */
  if (!meta_egl_has_extensions (egl, EGL_NO_DISPLAY, NULL,
                                "EGL_MESA_platform_surfaceless", NULL))
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                   "FRD copy requires a surfaceless EGL frontend");
      return EGL_NO_DISPLAY;
    }
  display = meta_egl_get_platform_display (egl, EGL_PLATFORM_SURFACELESS_MESA,
                                           EGL_DEFAULT_DISPLAY, NULL, error);
  if (display != EGL_NO_DISPLAY && !meta_egl_initialize (egl, display, error))
    {
      meta_egl_terminate (egl, display, NULL);
      return EGL_NO_DISPLAY;
    }
  if (virpipe && display != EGL_NO_DISPLAY)
    {
      const char *vendor = meta_egl_query_string (egl, display, EGL_VENDOR);
      if (!vendor || !strstr (vendor, "Mesa"))
        {
          g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                       "FRD virpipe copy did not select actual Mesa EGL");
          meta_egl_terminate (egl, display, NULL);
          return EGL_NO_DISPLAY;
        }
      g_message ("FRD virpipe copy actual EGL display vendor: %s", vendor);
    }
  return display;
}

static gboolean
probe_hardware_rendering (MetaRenderDevice *device)
{
  MetaEgl *egl = meta_backend_get_egl (meta_render_device_get_backend (device));
  EGLDisplay display = meta_render_device_get_egl_display (device);
  const EGLint config_attributes[] = {
    EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
    EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
    EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8,
    EGL_DEPTH_SIZE, 1, EGL_STENCIL_SIZE, 2, EGL_NONE
  };
  const EGLint context_attributes[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
  const EGLint surface_attributes[] = { EGL_WIDTH, 16, EGL_HEIGHT, 16, EGL_NONE };
  EGLConfig config;
  EGLContext context = EGL_NO_CONTEXT;
  EGLSurface surface = EGL_NO_SURFACE;
  g_autoptr (GError) error = NULL;
  gboolean accelerated = FALSE;
  const char *renderer, *vendor, *version;

  if (!meta_egl_choose_first_config (egl, display, config_attributes, &config, &error))
    goto out;
  context = meta_egl_create_context (egl, display, config, EGL_NO_CONTEXT,
                                     context_attributes, &error);
  if (context == EGL_NO_CONTEXT)
    goto out;
  surface = meta_egl_create_pbuffer_surface (egl, display, config,
                                            surface_attributes, &error);
  if (surface == EGL_NO_SURFACE ||
      !meta_egl_make_current (egl, display, surface, surface, context, &error))
    goto out;

  renderer = (const char *) glGetString (GL_RENDERER);
  vendor = (const char *) glGetString (GL_VENDOR);
  version = (const char *) glGetString (GL_VERSION);
  accelerated = meta_render_device_frd_copy_matches_renderer (
    META_RENDER_DEVICE_FRD_COPY (device), renderer);
  if (meta_render_device_frd_copy_uses_virpipe (META_RENDER_DEVICE_FRD_COPY (device)))
    g_message ("FRD virpipe copy actual EGL probe: vendor=%s renderer=%s version=%s match=%s; host GPU proof required separately",
               vendor ? vendor : "(null)", renderer ? renderer : "(null)",
               version ? version : "(null)", accelerated ? "YES" : "NO");
  else
    g_message ("FRD copy actual EGL probe: vendor=%s renderer=%s version=%s Mali=%s",
               vendor ? vendor : "(null)", renderer ? renderer : "(null)",
               version ? version : "(null)", accelerated ? "YES" : "NO");
  meta_egl_make_current (egl, display, EGL_NO_SURFACE, EGL_NO_SURFACE,
                         EGL_NO_CONTEXT, NULL);
out:
  if (error)
    g_warning ("FRD copy EGL probe failed: %s", error->message);
  if (surface != EGL_NO_SURFACE)
    meta_egl_destroy_surface (egl, display, surface, NULL);
  if (context != EGL_NO_CONTEXT)
    meta_egl_destroy_context (egl, display, context, NULL);
  return accelerated;
}

MetaDrmBuffer *
meta_render_device_frd_copy_allocate (MetaRenderDeviceFrdCopy *device,
                                       int width, int height, GError **error)
{
  return meta_frd_copy_pool_acquire (device->pool,
                                     META_RENDER_DEVICE (device),
                                     width, height, error);
}

static void
finalize (GObject *object)
{
  MetaRenderDeviceFrdCopy *device = META_RENDER_DEVICE_FRD_COPY (object);
  meta_frd_copy_pool_unref (device->pool);
  G_OBJECT_CLASS (meta_render_device_frd_copy_parent_class)->finalize (object);
}

static void
meta_render_device_frd_copy_class_init (MetaRenderDeviceFrdCopyClass *klass)
{
  MetaRenderDeviceClass *render_class = META_RENDER_DEVICE_CLASS (klass);
  render_class->create_egl_display = create_egl_display;
  render_class->probe_hardware_rendering = probe_hardware_rendering;
  G_OBJECT_CLASS (klass)->finalize = finalize;
}

static void
meta_render_device_frd_copy_init (MetaRenderDeviceFrdCopy *device)
{
  device->pool = meta_frd_copy_pool_new ();
  device->provider = g_strcmp0 (g_getenv ("MUTTER_DEBUG_FRD_VIRPIPE_COPY"), "1") == 0 ?
    META_FRD_COPY_PROVIDER_VIRPIPE : META_FRD_COPY_PROVIDER_MALI;
}

MetaRenderDeviceFrdCopy *
meta_render_device_frd_copy_new (MetaBackend *backend, MetaDeviceFile *file,
                                  GError **error)
{
  drmVersionPtr version = drmGetVersion (meta_device_file_get_fd (file));
  MetaRenderDeviceFrdCopy *device;
  gboolean supported = version && g_strcmp0 (version->name, "frd_dss") == 0;

  if (version)
    drmFreeVersion (version);
  if (!supported)
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                   "FRD copy is restricted to the frd_dss DRM driver");
      return NULL;
    }
  device = g_initable_new (META_TYPE_RENDER_DEVICE_FRD_COPY, NULL, error,
                            "backend", backend, "device-file", file, NULL);
  if (device &&
      (meta_render_device_get_egl_display (META_RENDER_DEVICE (device)) == EGL_NO_DISPLAY ||
       !meta_render_device_is_hardware_accelerated (META_RENDER_DEVICE (device))))
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                   "FRD copy requires its successfully probed actual EGL renderer");
      g_clear_object (&device);
    }
  return device;
}
