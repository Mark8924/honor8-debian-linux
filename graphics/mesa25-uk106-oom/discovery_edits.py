# SPDX-License-Identifier: MIT
"""Generic discovery from a successfully constructed hardware pipe screen.

DRM primary and render-node capabilities remain literal kernel facts. The
backend's real screen FD is borrowed, never presented as a nonexistent node.
"""
def once(text, old, new):
    if text.count(old) != 1:
        raise ValueError('unexpected discovery source: ' + old[:100])
    return text.replace(old,new,1)

SCREEN_FD = '''/* A successful hardware screen can use a separate native kernel interface
 * behind a DRM/KMS routing descriptor. Return its actual borrowed descriptor;
 * this is not a statement that the DRM device has a render node. */
int
dri_query_screen_device_fd(struct dri_screen *screen)
{
   struct pipe_screen *pscreen = screen ? screen->base.screen : NULL;
   if (!pscreen || !pscreen->caps.accelerated || !pscreen->get_screen_fd)
      return -1;
   return pscreen->get_screen_fd(pscreen);
}

'''

BORROWED_GBM = '''   /* GBM has already constructed its real hardware screen. Ask that
    * backend for the descriptor it actually uses before guessing a distinct
    * render-only device from the platform bus. Native non-DRM GPU transports
    * can legitimately use a primary-only KMS/PRIME routing descriptor. */
   int screen_fd = dri_query_screen_device_fd(gbm_dri->screen);
   if (screen_fd >= 0) {
      if (screen_fd == fd_display_gpu)
         return fd_display_gpu;
      struct stat screen_stat, display_stat;
      if (fstat(screen_fd, &screen_stat) || fstat(fd_display_gpu, &display_stat))
         return -1;
      if (!S_ISCHR(screen_stat.st_mode) || !S_ISCHR(display_stat.st_mode)) {
         errno = ENODEV;
         return -1;
      }
      if (screen_stat.st_rdev == display_stat.st_rdev)
         return fd_display_gpu;
      /* The screen FD is borrowed; display teardown owns only this duplicate. */
      return os_dupfd_cloexec(screen_fd);
   }

'''

SETUP_DEVICE = '''   /* Use the identity of a successfully constructed accelerated screen.
    * Registering a primary-only DRM association does not advertise a render
    * node, and cannot make an unconstructed display-only screen renderable. */
   int screen_fd = software ? -1 :
      dri_query_screen_device_fd(dri2_dpy->dri_screen_render_gpu);
   if (screen_fd >= 0) {
      dev = _eglFindDeviceFromScreen(screen_fd);
      if (!dev)
         return EGL_FALSE;
      disp->Device = dev;
      return EGL_TRUE;
   }

'''


def apply(upstream):
    result={}
    p='src/gallium/frontends/dri/dri2.c';s=(upstream/p).read_text()
    s=once(s,'int\ndri_query_compatible_render_only_device_fd(',SCREEN_FD+'int\ndri_query_compatible_render_only_device_fd(')
    result[p]=s
    p='src/gallium/frontends/dri/dri_util.h';s=(upstream/p).read_text()
    s=once(s,'PUBLIC int\ndri_query_compatible_render_only_device_fd(','''/* Borrowed actual hardware-screen descriptor; never close it. */
PUBLIC int
dri_query_screen_device_fd(struct dri_screen *screen);
PUBLIC int
dri_query_compatible_render_only_device_fd(''');result[p]=s
    p='src/gallium/targets/dri/dri.sym.in';s=(upstream/p).read_text()
    s=once(s,'\t\tdri_query_compatible_render_only_device_fd;', '\t\tdri_query_screen_device_fd;\n\t\tdri_query_compatible_render_only_device_fd;');result[p]=s
    p='src/egl/drivers/dri2/platform_drm.c';s=(upstream/p).read_text()
    s=once(s,'#include <dlfcn.h>','#include <errno.h>\n#include <dlfcn.h>')
    s=once(s,'   /* Display-only device, so return a compatible render-only device. */', BORROWED_GBM+'   /* Display-only device, so return a compatible render-only device. */');result[p]=s
    p='src/egl/drivers/dri2/egl_dri2.c';s=(upstream/p).read_text()
    s=once(s,'   /* fd_render_gpu is what we got from WSI, so might actually be a lie and',SETUP_DEVICE+'   /* fd_render_gpu is what we got from WSI, so might actually be a lie and');result[p]=s
    p='src/egl/main/egldevice.h';s=(upstream/p).read_text()
    s=once(s,'_eglFindDevice(int fd, bool software);','''_eglFindDevice(int fd, bool software);

/* Internal only: caller has successfully constructed an accelerated hardware
 * screen whose get_screen_fd() owns this real descriptor. */
_EGLDevice *
_eglFindDeviceFromScreen(int fd);''');result[p]=s
    p='src/egl/main/egldevice.c';s=(upstream/p).read_text()
    s=once(s,'   assert(device->available_nodes & ((1 << DRM_NODE_RENDER)));',
       '   assert(device->available_nodes & ((1 << DRM_NODE_RENDER) | (1 << DRM_NODE_PRIMARY)));')
    s=once(s,'''   dev->extensions = "EGL_EXT_device_drm EGL_EXT_device_drm_render_node";
   dev->EXT_device_drm = EGL_TRUE;
   dev->EXT_device_drm_render_node = EGL_TRUE;''','''   bool has_render_node = device->available_nodes & (1 << DRM_NODE_RENDER);
   dev->extensions = has_render_node ?
      "EGL_EXT_device_drm EGL_EXT_device_drm_render_node" : "EGL_EXT_device_drm";
   dev->EXT_device_drm = EGL_TRUE;
   dev->EXT_device_drm_render_node = has_render_node;''')
    s=once(s,' * The fd must be of a render-capable device, as there are only render-capable\n * devices in DeviceList.',
       ' * Ordinary lookup never adds a device. Only a successful hardware screen\n * may additionally register its real primary-only DRM association.')
    s=once(s,'_EGLDevice *\n_eglFindDevice(int fd, bool software)',
       'static _EGLDevice *\n_eglFindDeviceInternal(int fd, bool software, bool from_hardware_screen)')
    s=once(s,'''   /* Couldn't find an EGLDevice for the device. */
   dev = NULL;

cleanup_drm:
   drmFreeDevice(&device);''','''   /* A real primary DRM association is sufficient for EXT_device_drm.
    * This admission is reachable only from a successfully constructed hardware
    * screen; ordinary enumeration must not classify all KMS devices as GPUs. */
   dev = NULL;
   if (from_hardware_screen &&
       (device->available_nodes & (1 << DRM_NODE_PRIMARY)) &&
       device->nodes[DRM_NODE_PRIMARY] && _eglAddDRMDevice(device) == 0) {
      dev = _eglGlobal.DeviceList;
      while (dev->Next)
         dev = dev->Next;
      device = NULL; /* The newly registered EGLDevice owns this allocation. */
   }

cleanup_drm:
   if (device)
      drmFreeDevice(&device);''')
    s=once(s,'''#ifdef HAVE_LIBDRM
drmDevicePtr
_eglDeviceDrm(_EGLDevice *dev)''','''_EGLDevice *
_eglFindDevice(int fd, bool software)
{
   return _eglFindDeviceInternal(fd, software, false);
}

_EGLDevice *
_eglFindDeviceFromScreen(int fd)
{
   return _eglFindDeviceInternal(fd, false, true);
}

#ifdef HAVE_LIBDRM
drmDevicePtr
_eglDeviceDrm(_EGLDevice *dev)''')
    s=once(s,'''      if (!(devices[i]->available_nodes & (1 << DRM_NODE_RENDER))) {
         drmFreeDevice(&devices[i]);
         continue;
      }''','''      if (!(devices[i]->available_nodes & (1 << DRM_NODE_RENDER))) {
         /* Keep a primary-only association only after a real hardware screen
          * registered it. No speculative GPU device is added at enumeration. */
         bool known = false;
         for (_EGLDevice *existing = _eglGlobal.DeviceList->Next;
              existing; existing = existing->Next) {
            if (drmDevicesEqual(devices[i], existing->device)) {
               known = true;
               break;
            }
         }
         if (!known) {
            drmFreeDevice(&devices[i]);
            continue;
         }
      }''')
    result[p]=s
    return result
