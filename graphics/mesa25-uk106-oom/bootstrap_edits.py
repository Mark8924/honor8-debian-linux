# SPDX-License-Identifier: MIT
"""Primary-only EGL bootstrap through a real, temporary DRI hardware screen."""
from discovery_edits import once


PROBE = '''/* Initial EGLDevice discovery has no display/context. Construct the real
 * DRI hardware screen with invalidate support, query its actual capabilities
 * and borrowed routing FD, then destroy every temporary owner. No EGL calls,
 * drawable, context, command construction or GPU submission occurs here. */
static EGLBoolean
dri2_probe_primary_device(int fd)
{
#ifdef HAVE_LIBDRM
   const __DRIextension *extensions[] = {&use_invalidate.base, NULL};
   const struct dri_config **configs = NULL;
   struct stat original, actual;
   if (fstat(fd, &original) || !S_ISCHR(original.st_mode))
      return EGL_FALSE;
   struct dri_screen *screen = driCreateNewScreen3(
      0, fd, extensions, DRI_SCREEN_DRI3, &configs, false, false, NULL);
   if (!screen)
      return EGL_FALSE;
   int screen_fd = dri_query_screen_device_fd(screen);
   EGLBoolean supported = screen->base.screen &&
      screen->base.screen->caps.graphics && screen_fd >= 0 &&
      !fstat(screen_fd, &actual) && S_ISCHR(actual.st_mode) &&
      actual.st_rdev == original.st_rdev;
   /* driDestroyScreen preserves the supplied FD. The borrowed screen FD is
    * owned by its screen/pipe-loader; never close it separately. */
   driDestroyScreen(screen);
   if (configs) {
      for (unsigned i = 0; configs[i]; ++i)
         free((struct dri_config *)configs[i]);
      free(configs);
   }
   return supported;
#else
   return EGL_FALSE;
#endif
}

'''

REFRESH = '''int
_eglDeviceRefreshList(void)
{
   /* Serialize temporary hardware probes, never while holding the EGL
    * global lock. In particular a DRI constructor must not recurse into a
    * global-lock owner. Both known callers enter without that lock. */
   static simple_mtx_t refresh_mutex = SIMPLE_MTX_INITIALIZER;
   simple_mtx_lock(&refresh_mutex);
#ifdef HAVE_LIBDRM
   simple_mtx_lock(_eglGlobal.Mutex);
   for (_EGLDevice *dev = _eglGlobal.DeviceList->Next; dev; dev = dev->Next)
      dev->Seen = EGL_FALSE;
   simple_mtx_unlock(_eglGlobal.Mutex);
   drmDevicePtr devices[64];
   int num_devs = drmGetDevices2(0, devices, ARRAY_SIZE(devices));
   for (int i = 0; i < num_devs; i++) {
      drmDevicePtr device = devices[i];
      bool supported = device->available_nodes & (1 << DRM_NODE_RENDER);
      if (!supported &&
          (device->available_nodes & (1 << DRM_NODE_PRIMARY)) &&
          device->nodes[DRM_NODE_PRIMARY]) {
         /* An existing primary association already has a successful real
          * hardware screen as its witness. Unknown primaries need a probe. */
         simple_mtx_lock(_eglGlobal.Mutex);
         for (_EGLDevice *known = _eglGlobal.DeviceList->Next; known;
              known = known->Next) {
            if (known->Available && drmDevicesEqual(device, known->device)) {
               supported = true;
               break;
            }
         }
         simple_mtx_unlock(_eglGlobal.Mutex);
         if (!supported && _eglDriver.ProbeDevice) {
            int fd = open(device->nodes[DRM_NODE_PRIMARY], O_RDWR | O_CLOEXEC);
            if (fd >= 0) {
               drmDevicePtr opened = NULL;
               /* Reject a path that changed identity since enumeration. */
               if (!drmGetDevice2(fd, 0, &opened) &&
                   drmDevicesEqual(device, opened))
                  supported = _eglDriver.ProbeDevice(fd);
               if (opened)
                  drmFreeDevice(&opened);
               close(fd);
            }
         }
      }
      int ret = -1;
      if (supported) {
         simple_mtx_lock(_eglGlobal.Mutex);
         ret = _eglAddDRMDevice(device);
         simple_mtx_unlock(_eglGlobal.Mutex);
      }
      if (ret != 0)
         drmFreeDevice(&devices[i]);
   }
#endif
   /* Handles persist, but an absent device is not enumerated. A primary
    * that reappears after absence must acquire a new real-screen witness. */
   int count = 0;
   simple_mtx_lock(_eglGlobal.Mutex);
   for (_EGLDevice *dev = _eglGlobal.DeviceList; dev; dev = dev->Next) {
      if (dev != &_eglSoftwareDevice && !dev->Seen)
         dev->Available = EGL_FALSE;
      if (dev == &_eglSoftwareDevice || dev->Available)
         count++;
   }
   simple_mtx_unlock(_eglGlobal.Mutex);
   simple_mtx_unlock(&refresh_mutex);
   return count;
}'''

DEVICE_FD = '''static int
device_get_fd(_EGLDisplay *disp, _EGLDevice *dev)
{
#ifdef HAVE_LIBDRM
   int fd = disp->Options.fd;
   /* A supplied EGL_DRM_MASTER_FD_EXT is already owned by the display.
    * Preserve its actual file/master authority through a separate duplicate;
    * reopening its pathname would lose that file's permissions/auth state. */
   if (fd) {
      if (dev != _eglFindDevice(fd, false)) {
         errno = EINVAL;
         return -1;
      }
      if (drmGetNodeTypeFromFd(fd) != DRM_NODE_PRIMARY || !drmIsMaster(fd)) {
         errno = EACCES;
         return -1;
      }
      return os_dupfd_cloexec(fd);
   }
   bool primary = disp->Options.ForceSoftware ||
      !_eglDeviceSupports(dev, _EGL_DEVICE_DRM_RENDER_NODE);
   const char *node = _eglQueryDeviceStringEXT(
      dev, primary ? EGL_DRM_DEVICE_FILE_EXT : EGL_DRM_RENDER_NODE_FILE_EXT);
   if (!node) {
      errno = ENODEV;
      return -1;
   }
   /* A primary-only hardware device was admitted only after a real screen
    * probe. Opening it still grants no authentication or master permission. */
   return loader_open_device(node);
#else
   _eglLog(_EGL_FATAL,
           "Driver bug: Built without libdrm, yet using a HW device");
   return -1;
#endif
}'''


def replace_function(text, signature, replacement):
    start = text.index(signature)
    opening = text.index('{', start)
    depth, end = 1, opening + 1
    while depth:
        depth += (text[end] == '{') - (text[end] == '}')
        end += 1
    return text[:start] + replacement + text[end:]


def apply(upstream, candidate):
    result = {}
    p = 'src/egl/main/egldriver.h'
    s = (upstream / p).read_text()
    s = once(s, '   EGLBoolean (*Terminate)(_EGLDisplay *disp);',
             '''   EGLBoolean (*Terminate)(_EGLDisplay *disp);
   /* Optional no-context/job hardware probe. Called outside global mutex. */
   EGLBoolean (*ProbeDevice)(int fd);''')
    result[p] = s
    p = 'src/egl/drivers/dri2/egl_dri2.c'
    s = (candidate / p).read_text()
    s = once(s, 'const _EGLDriver _eglDriver = {', PROBE + 'const _EGLDriver _eglDriver = {')
    s = once(s, '   .Initialize = dri2_initialize,',
             '   .Initialize = dri2_initialize,\n   .ProbeDevice = dri2_probe_primary_device,')
    result[p] = s
    p = 'src/egl/main/egldevice.c'
    s = (candidate / p).read_text()
    s = once(s, '#include "eglcurrent.h"', '''#include <fcntl.h>
#include <unistd.h>
#include "egldriver.h"
extern const _EGLDriver _eglDriver;
#include "eglcurrent.h"''')
    s = once(s, '   _EGLDevice *Next;', '''   _EGLDevice *Next;
   /* Opaque handles persist; only currently available devices enumerate. */
   EGLBoolean Available;
   EGLBoolean Seen;''')
    s = once(s, '      if (drmDevicesEqual(device, dev->device) != 0)\n         return 1;',
             '''      if (drmDevicesEqual(device, dev->device) != 0) {
         dev->Available = dev->Seen = EGL_TRUE;
         return 1;
      }''')
    s = once(s, '   dev->device = device;',
             '   dev->device = device;\n   dev->Available = dev->Seen = EGL_TRUE;')
    s = once(s, '''          drmDevicesEqual(device, dev->device) != 0) {
         goto cleanup_drm;''', '''          drmDevicesEqual(device, dev->device) != 0) {
         if (from_hardware_screen)
            dev->Available = dev->Seen = EGL_TRUE;
         goto cleanup_drm;''')
    s = replace_function(s, 'int\n_eglDeviceRefreshList(', REFRESH)
    s = once(s, '''   simple_mtx_lock(_eglGlobal.Mutex);

   num_devs = _eglDeviceRefreshList();
   devs = _eglGlobal.DeviceList;''', '''   /* Driver construction must not happen while the global mutex is held. */
   _eglDeviceRefreshList();
   simple_mtx_lock(_eglGlobal.Mutex);
   num_devs = 0;
   for (dev = _eglGlobal.DeviceList; dev; dev = dev->Next)
      num_devs += dev == &_eglSoftwareDevice || dev->Available;
   devs = _eglGlobal.DeviceList;''')
    s = once(s, '''   for (i = 0, dev = devs; dev && i < max_devices; i++) {
      devices[i] = dev;
      dev = dev->Next;
   }''', '''   for (i = 0, dev = devs; dev && i < max_devices; dev = dev->Next) {
      if (dev->Available)
         devices[i++] = dev;
   }''')
    s = replace_function(s, '_EGLDevice *\n_eglDeviceNext(', '''_EGLDevice *
_eglDeviceNext(_EGLDevice *dev)
{
   simple_mtx_lock(_eglGlobal.Mutex);
   dev = dev ? dev->Next : NULL;
   while (dev && !dev->Available)
      dev = dev->Next;
   simple_mtx_unlock(_eglGlobal.Mutex);
   return dev;
}''')
    s = once(s, ' * Must be called with the global lock held.',
             ' * Takes the global lock only around list accesses, never a driver probe.')
    result[p] = s
    p = 'src/egl/drivers/dri2/platform_device.c'
    s = (upstream / p).read_text()
    s = once(s, '#include <dlfcn.h>', '#include <errno.h>\n#include <dlfcn.h>\n#include "util/os_file.h"')
    result[p] = replace_function(s, 'static int\ndevice_get_fd(', DEVICE_FD)
    p = 'src/egl/main/egldisplay.c'
    s = (upstream / p).read_text()
    s = once(s, '''   if (fd != -1 && display->Options.fd == 0) {
      display->Options.fd = os_dupfd_cloexec(fd);
      if (display->Options.fd == -1) {
         /* Do not (really) need to teardown the display */
         _eglError(EGL_BAD_ALLOC, "eglGetPlatformDisplay");
         return NULL;
      }
   }''', '''   if (fd != -1) {
      /* Concurrent platform-display lookups share this owner. Publish only
       * a successful duplicate; failed allocation leaves the retry sentinel. */
      simple_mtx_lock(&display->Mutex);
      if (display->Options.fd == 0) {
         int owned_fd = os_dupfd_cloexec(fd);
         if (owned_fd < 0) {
            simple_mtx_unlock(&display->Mutex);
            _eglError(EGL_BAD_ALLOC, "eglGetPlatformDisplay");
            return NULL;
         }
         display->Options.fd = owned_fd;
      }
      simple_mtx_unlock(&display->Mutex);
   }''')
    result[p] = s
    return result
