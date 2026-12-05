import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

// Wayland clients can commit their restored size after Mutter clears maximize.
const GEOMETRY_SETTLE_MS = 120;

function fitFrame(frame, area) {
    const width = Math.min(frame.width, area.width);
    const height = Math.min(frame.height, area.height);
    const x = Math.min(Math.max(frame.x, area.x), area.x + area.width - width);
    const y = Math.min(Math.max(frame.y, area.y), area.y + area.height - height);
    return {x, y, width, height};
}

export default class FrdWindowPlacement extends Extension {
    enable() {
        this._windows = new Map();
        global.display.connectObject('window-created', (_display, window) => this._watch(window), this);
        for (const actor of global.get_window_actors())
            this._watch(actor.meta_window);
    }

    disable() {
        global.display.disconnectObject(this);
        for (const window of this._windows.keys())
            this._unwatch(window);
    }

    _watch(window) {
        if (this._windows.has(window) || window.get_window_type() !== Meta.WindowType.NORMAL)
            return;
        const maximized = Boolean(window.get_maximized());
        const state = {
            maximized, timer: 0, restoring: false, requested: false,
            normalFrame: maximized || window.is_fullscreen() ? null : window.get_frame_rect(),
        };
        this._windows.set(window, state);
        const update = () => this._checkMaximized(window, state);
        const geometry = () => this._geometryChanged(window, state);
        window.connectObject(
            'notify::maximized-horizontally', update,
            'notify::maximized-vertically', update,
            'position-changed', geometry,
            'size-changed', geometry,
            'unmanaged', () => this._unwatch(window),
            this);
    }

    _cancel(state) {
        if (state.timer)
            GLib.Source.remove(state.timer);
        state.timer = 0;
        state.restoring = false;
        state.requested = false;
    }

    _unwatch(window) {
        this._cancel(this._windows.get(window));
        window.disconnectObject(this);
        this._windows.delete(window);
    }

    _checkMaximized(window, state) {
        const maximized = Boolean(window.get_maximized());
        if (maximized === state.maximized)
            return;
        state.maximized = maximized;
        this._cancel(state);
        if (maximized)
            return;
        state.restoring = true;
        this._queueRestore(window, state);
    }

    _geometryChanged(window, state) {
        if (window.get_maximized() || window.is_fullscreen() || window.minimized)
            return;
        if (state.restoring)
            this._queueRestore(window, state);
        else if (!state.maximized)
            state.normalFrame = window.get_frame_rect();
    }

    _queueRestore(window, state) {
        if (state.timer)
            GLib.Source.remove(state.timer);
        state.timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, GEOMETRY_SETTLE_MS, () => {
            state.timer = 0;
            if (!state.requested && this._fit(window, state)) {
                state.requested = true;
                this._queueRestore(window, state);
            } else {
                this._cancel(state);
                this._geometryChanged(window, state);
            }
            return GLib.SOURCE_REMOVE;
        });
    }

    _fit(window, state) {
        if (window.minimized || window.is_fullscreen() || window.get_maximized() || !window.allows_move())
            return false;
        const frame = window.get_frame_rect();
        const area = window.get_work_area_current_monitor();
        if (!area || area.width <= 0 || area.height <= 0 || frame.width <= 0 || frame.height <= 0)
            return false;
        const saved = state.normalFrame;
        const desired = saved?.width > 0 && saved.height > 0 && window.allows_resize() ? saved : frame;
        const {x, y, width, height} = fitFrame(desired, area);
        if (x === frame.x && y === frame.y && width === frame.width && height === frame.height)
            return false;
        if (width === frame.width && height === frame.height)
            window.move_frame(false, x, y);
        else
            window.move_resize_frame(false, x, y, width, height);
        return true;
    }
}
