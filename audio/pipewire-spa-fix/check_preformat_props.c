/* SPDX-License-Identifier: MIT
 * Exercise the actual dynamically loaded SPA converter, without ALSA or PCM.
 * A failed notification is observable independently of an updated property.
 */
#include <dlfcn.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <spa/utils/names.h>
#include <spa/support/plugin.h>
#include <spa/support/log-impl.h>
#include <spa/node/node.h>
#include <spa/node/utils.h>
#include <spa/param/props.h>
#include <spa/pod/builder.h>
#include <spa/pod/parser.h>

SPA_LOG_IMPL(logger);
struct observation { unsigned events; uint32_t flags; };
static void on_info(void *data, const struct spa_node_info *info)
{
    struct observation *o = data;
    if (!(info->change_mask & SPA_NODE_CHANGE_MASK_PARAMS)) return;
    for (uint32_t i = 0; i < info->n_params; i++)
        if (info->params[i].id == SPA_PARAM_Props) {
            o->events++;
            o->flags = info->params[i].flags;
        }
}
static void fail(const char *text) { fprintf(stderr, "%s\n", text); exit(2); }
int main(int argc, char **argv)
{
    if (argc != 2) fail("usage: check_preformat_props libspa-audioconvert.so");
    void *dl = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!dl) fail(dlerror());
    spa_handle_factory_enum_func_t enumerate = dlsym(dl, SPA_HANDLE_FACTORY_ENUM_FUNC_NAME);
    if (!enumerate) fail("factory enumerator missing");
    uint32_t index = 0;
    const struct spa_handle_factory *factory = NULL, *item;
    while (enumerate(&item, &index) == 1)
        if (strcmp(item->name, SPA_NAME_AUDIO_CONVERT) == 0) { factory = item; break; }
    if (!factory) fail("audio.convert factory missing");
    struct spa_handle *handle = calloc(1, spa_handle_factory_get_size(factory, NULL));
    if (!handle) fail("allocation");
    logger.log.level = SPA_LOG_LEVEL_ERROR;
    struct spa_support support = SPA_SUPPORT_INIT(SPA_TYPE_INTERFACE_Log, &logger);
    if (spa_handle_factory_init(factory, handle, NULL, &support, 1) < 0) fail("factory init");
    void *iface;
    if (spa_handle_get_interface(handle, SPA_TYPE_INTERFACE_Node, &iface) < 0) fail("node interface");
    struct spa_node *node = iface;
    struct observation observed = {0};
    struct spa_hook hook = {0};
    const struct spa_node_events events = { SPA_VERSION_NODE_EVENTS, .info = on_info };
    if (spa_node_add_listener(node, &hook, &events, &observed) < 0) fail("listener");
    unsigned checks = 0, missing = 0;
    /* Never configure a port or open a device. Test alternating mute and volume. */
    for (unsigned trial = 0; trial < 8; trial++) {
        bool mute = trial % 2;
        float vol = (float)(trial + 1) / 16.0f, volumes[2] = {vol, vol};
        uint8_t buffer[256];
        struct spa_pod_builder b = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
        struct spa_pod *props = spa_pod_builder_add_object(&b,
            SPA_TYPE_OBJECT_Props, SPA_PARAM_Props,
            SPA_PROP_mute, SPA_POD_Bool(mute),
            SPA_PROP_channelVolumes, SPA_POD_Array(sizeof(float), SPA_TYPE_Float, 2, volumes));
        unsigned before = observed.events;
        uint32_t flags = observed.flags;
        if (spa_node_set_param(node, SPA_PARAM_Props, 0, props) < 0) fail("set Props");
        uint8_t readbuf[4096];
        struct spa_pod_builder rb = SPA_POD_BUILDER_INIT(readbuf, sizeof(readbuf));
        uint32_t state = 0;
        struct spa_pod *actual;
        if (spa_node_enum_params_sync(node, SPA_PARAM_Props, &state, NULL, &actual, &rb) != 1) fail("read Props");
        bool got_mute = !mute;
        const struct spa_pod *got_volumes = NULL;
        if (spa_pod_parse_object(actual, SPA_TYPE_OBJECT_Props, NULL,
            SPA_PROP_mute, SPA_POD_Bool(&got_mute),
            SPA_PROP_channelVolumes, SPA_POD_Pod(&got_volumes)) < 0) fail("parse Props");
        float got[2];
        if (got_mute != mute || spa_pod_copy_array(got_volumes, SPA_TYPE_Float, got, 2) != 2 ||
            fabsf(got[0] - vol) > 1e-6f || fabsf(got[1] - vol) > 1e-6f) fail("actual Props mismatch");
        checks++;
        if (observed.events <= before || !((observed.flags ^ flags) & SPA_PARAM_INFO_SERIAL)) missing++;
    }
    spa_hook_remove(&hook);
    spa_handle_clear(handle);
    free(handle);
    dlclose(dl);
    printf("{\"property_checks\":%u,\"missing_notifications\":%u,\"PCM_opens\":0}\n", checks, missing);
    return missing ? 1 : 0;
}
