# SPDX-License-Identifier: MIT
"""Share honest node/screen validation; add bounded primary-only surfaceless."""
from discovery_edits import once
from bootstrap_edits import replace_function

NODE = '''/* Borrowed immutable node path; opaque devices survive refresh. Availability
 * and the advertised node remain literal facts, not authentication authority. */
const char *
_eglDeviceDRMNode(_EGLDevice *dev, int node_type)
{
   const char *node = NULL;
#ifdef HAVE_LIBDRM
   simple_mtx_lock(_eglGlobal.Mutex);
   if (dev && dev->Available && dev->EXT_device_drm &&
       (node_type == DRM_NODE_PRIMARY || node_type == DRM_NODE_RENDER) &&
       (dev->device->available_nodes & (1 << node_type)))
      node = dev->device->nodes[node_type];
   simple_mtx_unlock(_eglGlobal.Mutex);
#endif
   return node;
}

'''

HELPERS = '''/* Open only an actual available node, retaining ordinary access failures.
 * Revalidate the opened file's node type/device identity before a screen can
 * use it. This grants neither authentication nor DRM master. */
int
dri2_open_device_drm(_EGLDevice *dev, int node_type)
{
#ifdef HAVE_LIBDRM
   const char *node = _eglDeviceDRMNode(dev, node_type);
   if (!node) {
      errno = ENODEV;
      return -1;
   }
   int fd = loader_open_device(node);
   if (fd < 0)
      return -1;
   drmDevicePtr actual = NULL;
   int ret = drmGetDevice2(fd, 0, &actual);
   int error = ret < 0 ? -ret : ENODEV;
   bool matches = ret == 0 && actual &&
      drmGetNodeTypeFromFd(fd) == node_type &&
      drmDevicesEqual(actual, _eglDeviceDrm(dev));
   if (actual)
      drmFreeDevice(&actual);
   if (!matches) {
      close(fd);
      errno = error;
      return -1;
   }
   return fd;
#else
   errno = ENOSYS;
   return -1;
#endif
}

/* A successful DRI screen is the witness. No driver alias, software marker or
 * DRM node name substitutes for actual accelerated graphics and FD identity. */
EGLBoolean
dri2_is_hardware_screen_for_fd(struct dri_screen *screen, int fd)
{
   int screen_fd = dri_query_screen_device_fd(screen);
   struct stat original, actual;
   return screen && screen->base.screen &&
      screen->base.screen->caps.graphics && screen_fd >= 0 &&
      !fstat(fd, &original) && !fstat(screen_fd, &actual) &&
      S_ISCHR(original.st_mode) && S_ISCHR(actual.st_mode) &&
      actual.st_rdev == original.st_rdev;
}

'''

SURFACELESS = '''/* Dispose partial ownership before closing a candidate FD or trying another
 * node. In particular configs are independent of the DRI screen allocation. */
static void
surfaceless_destroy_partial_screen(struct dri2_egl_display *dri2_dpy)
{
   if (dri2_dpy->dri_screen_display_gpu &&
       dri2_dpy->dri_screen_display_gpu != dri2_dpy->dri_screen_render_gpu)
      driDestroyScreen(dri2_dpy->dri_screen_display_gpu);
   if (dri2_dpy->dri_screen_render_gpu)
      driDestroyScreen(dri2_dpy->dri_screen_render_gpu);
   dri2_dpy->dri_screen_render_gpu = NULL;
   dri2_dpy->dri_screen_display_gpu = NULL;
   dri2_dpy->own_dri_screen = false;
   if (dri2_dpy->driver_configs) {
      for (unsigned i = 0; dri2_dpy->driver_configs[i]; ++i)
         free((struct dri_config *)dri2_dpy->driver_configs[i]);
      free(dri2_dpy->driver_configs);
      dri2_dpy->driver_configs = NULL;
   }
}

static bool
surfaceless_probe_device(_EGLDisplay *disp, bool swrast, bool zink)
{
   struct dri2_egl_display *dri2_dpy = dri2_egl_display(disp);
   _EGLDevice *requested = disp->Device;
   bool specified = _eglHasAttrib(disp, EGL_DEVICE_EXT);
   /* Preserve global render-node priority and device order. The bounded
    * second hardware pass considers only already-proven primary-only nodes;
    * no second temporary discovery probe or software override is required. */
   unsigned passes = swrast ? 1 : 2;
   for (unsigned pass = 0; pass < passes; ++pass) {
      int node_type = swrast || pass ? DRM_NODE_PRIMARY : DRM_NODE_RENDER;
      for (_EGLDevice *dev = _eglGlobal.DeviceList; dev;
           dev = _eglDeviceNext(dev)) {
         if (!_eglDeviceSupports(dev, _EGL_DEVICE_DRM) ||
             (specified && dev != requested))
            continue;
         if (!swrast && pass &&
             _eglDeviceSupports(dev, _EGL_DEVICE_DRM_RENDER_NODE))
            continue;
         dri2_dpy->fd_render_gpu = dri2_open_device_drm(dev, node_type);
         if (dri2_dpy->fd_render_gpu < 0)
            continue;
         disp->Device = dev;

         char *driver_name = loader_get_driver_for_fd(dri2_dpy->fd_render_gpu);
         if (swrast) {
            /* Retain the existing kms_swrast policy, only when requested. */
            if (driver_name && (strcmp(driver_name, "vgem") == 0 ||
                                strcmp(driver_name, "virtio_gpu") == 0))
               dri2_dpy->driver_name = strdup("kms_swrast");
            free(driver_name);
         } else {
            dri2_dpy->driver_name = driver_name;
         }
         if (dri2_dpy->driver_name && dri2_load_driver(disp)) {
            dri2_dpy->loader_extensions = swrast || zink ?
               swrast_loader_extensions : image_loader_extensions;
            dri2_dpy->fd_display_gpu = dri2_dpy->fd_render_gpu;
            if (!dri2_create_screen(disp)) {
               _eglLog(_EGL_WARNING, "DRI2: failed to create screen");
               goto retry;
            }
            struct dri_screen *screen = dri2_dpy->dri_screen_render_gpu;
            if (!screen || !screen->base.screen ||
                !screen->base.screen->caps.graphics)
               goto retry;
            if (!swrast && pass &&
                !dri2_is_hardware_screen_for_fd(screen, dri2_dpy->fd_render_gpu))
               goto retry;
            return true;
         }
retry:
         surfaceless_destroy_partial_screen(dri2_dpy);
         free(dri2_dpy->driver_name);
         dri2_dpy->driver_name = NULL;
         close(dri2_dpy->fd_render_gpu);
         dri2_dpy->fd_render_gpu = dri2_dpy->fd_display_gpu = -1;
         disp->Device = requested;
      }
   }
   disp->Device = requested;
   return false;
}'''


def apply(upstream, candidate):
    result = {}
    p = 'src/egl/main/egldevice.c'
    s = (candidate / p).read_text()
    s = once(s, '_EGLDevice *\n_eglDeviceNext(', NODE + '_EGLDevice *\n_eglDeviceNext(')
    result[p] = s
    p = 'src/egl/main/egldevice.h'
    s = (candidate / p).read_text()
    s = once(s, '_EGLDevice *\n_eglDeviceNext(', '''/* Borrowed actual available DRM node; not permission or GPU authority. */
const char *
_eglDeviceDRMNode(_EGLDevice *dev, int node_type);

_EGLDevice *
_eglDeviceNext(''')
    result[p] = s
    p = 'src/egl/drivers/dri2/egl_dri2.h'
    s = (upstream / p).read_text()
    s = once(s, 'EGLBoolean\ndri2_create_screen(', '''int
dri2_open_device_drm(_EGLDevice *dev, int node_type);

EGLBoolean
dri2_is_hardware_screen_for_fd(struct dri_screen *screen, int fd);

EGLBoolean
dri2_create_screen(''')
    result[p] = s
    p = 'src/egl/drivers/dri2/egl_dri2.c'
    s = (candidate / p).read_text()
    s = once(s, 'static EGLBoolean\ndri2_probe_primary_device(', HELPERS + 'static EGLBoolean\ndri2_probe_primary_device(')
    s = once(s, '   struct stat original, actual;\n   if (fstat(fd, &original)',
             '   struct stat original;\n   if (fstat(fd, &original)')
    s = once(s, '''   int screen_fd = dri_query_screen_device_fd(screen);
   EGLBoolean supported = screen->base.screen &&
      screen->base.screen->caps.graphics && screen_fd >= 0 &&
      !fstat(screen_fd, &actual) && S_ISCHR(actual.st_mode) &&
      actual.st_rdev == original.st_rdev;''',
             '   EGLBoolean supported = dri2_is_hardware_screen_for_fd(screen, fd);')
    result[p] = s
    p = 'src/egl/drivers/dri2/platform_device.c'
    s = (candidate / p).read_text()
    s = once(s, '''   const char *node = _eglQueryDeviceStringEXT(
      dev, primary ? EGL_DRM_DEVICE_FILE_EXT : EGL_DRM_RENDER_NODE_FILE_EXT);
   if (!node) {
      errno = ENODEV;
      return -1;
   }
   /* A primary-only hardware device was admitted only after a real screen
    * probe. Opening it still grants no authentication or master permission. */
   return loader_open_device(node);''', '''   /* Share literal node availability, real FD identity and permission errors
    * with surfaceless. Supplied master-FD ownership above is unchanged. */
   return dri2_open_device_drm(dev, primary ? DRM_NODE_PRIMARY : DRM_NODE_RENDER);''')
    result[p] = s
    p = 'src/egl/drivers/dri2/platform_surfaceless.c'
    s = (upstream / p).read_text()
    result[p] = replace_function(s, 'static bool\nsurfaceless_probe_device(', SURFACELESS)
    return result
