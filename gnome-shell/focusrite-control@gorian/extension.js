import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import * as Slider from 'resource:///org/gnome/shell/ui/slider.js';

const BUS = 'dev.gorian.FocusriteControl';
const PATH = '/dev/gorian/FocusriteControl';
const IFACE = 'dev.gorian.FocusriteControl';

function unpackString(value) {
    if (value == null)
        return '';
    if (typeof value === 'string')
        return value;
    const unpacked = value.deepUnpack ? value.deepUnpack() : value;
    if (typeof unpacked === 'string')
        return unpacked;
    if (Array.isArray(unpacked))
        return unpackString(unpacked[0]);
    return String(unpacked);
}

const FocusriteIndicator = GObject.registerClass(
class FocusriteIndicator extends PanelMenu.Button {
    _init() {
        super._init(0.5, 'Focusrite Control', false);
        this._proxy = null;
        this._signal = 0;
        this._syncing = false;
        this._hpTimer = 0;
        this._watch = 0;

        this.add_child(new St.Icon({
            icon_name: 'audio-card-symbolic',
            style_class: 'system-status-icon',
        }));

        this._buildMenu();
        this._watch = Gio.DBus.watch_name(
            Gio.BusType.SESSION,
            BUS,
            Gio.BusNameWatcherFlags.NONE,
            () => this._onNameAppeared(),
            () => this._onNameVanished()
        );
        this.menu.connect('open-state-changed', (_menu, open) => {
            if (open)
                this._refresh();
        });
    }

    _buildMenu() {
        const holder = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const box = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'focusrite-menu',
            x_expand: true,
        });
        holder.add_child(box);
        this.menu.addMenuItem(holder);

        this._title = new St.Label({text: 'Focusrite', style_class: 'focusrite-title'});
        box.add_child(this._title);
        this._sub = new St.Label({
            text: 'Łączenie…',
            style_class: 'focusrite-muted',
        });
        box.add_child(this._sub);

        this._body = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL});
        box.add_child(this._body);

        this._phantom = this._key('48V', 'focusrite-phantom');
        this._bindToggle(this._phantom, 'phantom');
        const phRow = new St.BoxLayout({style: 'margin-top: 8px;'});
        phRow.add_child(this._phantom);
        this._body.add_child(phRow);

        this._in1 = this._inputRow(1);
        this._in2 = this._inputRow(2);
        this._body.add_child(this._in1.row);
        this._body.add_child(this._in2.row);

        this._body.add_child(new St.Label({
            text: 'Słuchawki 1',
            style_class: 'focusrite-section',
        }));
        const hpRow = new St.BoxLayout({style: 'margin-top: 4px;'});
        this._slider = new Slider.Slider(1);
        this._slider.x_expand = true;
        this._slider.add_style_class_name('focusrite-slider');
        this._slider.connect('notify::value', () => this._onSlider());
        hpRow.add_child(this._slider);
        this._hpLabel = new St.Label({
            text: '—',
            style: 'min-width: 3.2em; padding-left: 8px;',
        });
        hpRow.add_child(this._hpLabel);
        this._mute = this._key('Wycisz', 'focusrite-mute');
        this._bindToggle(this._mute, 'hp-mute');
        hpRow.add_child(this._mute);
        this._body.add_child(hpRow);

        this._presetSection = new St.Label({
            text: 'Profile',
            style_class: 'focusrite-section',
        });
        this._body.add_child(this._presetSection);
        this._presetBox = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'focusrite-presets',
        });
        this._body.add_child(this._presetBox);
        this._presetButtons = [];
        this._presetKey = '';

        this._persist = new PopupMenu.PopupSwitchMenuItem('Pamiętaj 48V', false);
        this._persist.connect('toggled', (_item, state) => {
            if (this._syncing)
                return;
            this._set('persist', state ? 'on' : 'off');
        });
        this.menu.addMenuItem(this._persist);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        this._openItem = new PopupMenu.PopupMenuItem('Otwórz Focusrite Control');
        this._openItem.connect('activate', () => this._open());
        this.menu.addMenuItem(this._openItem);
        this._applyOffline();
    }

    _inputRow(n) {
        const row = new St.BoxLayout({style: 'margin-top: 8px;'});
        row.add_child(new St.Label({
            text: `Wejście ${n}`,
            x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
        }));
        const inst = this._key('INST', 'focusrite-inst');
        const air = this._key('AIR', 'focusrite-air');
        const pad = this._key('PAD', 'focusrite-pad');
        this._bindToggle(inst, `inst${n}`);
        this._bindToggle(air, `air${n}`);
        this._bindToggle(pad, `pad${n}`);
        row.add_child(inst);
        row.add_child(air);
        row.add_child(pad);
        return {row, inst, air, pad};
    }

    _key(label, style) {
        return new St.Button({
            label,
            toggle_mode: true,
            style_class: `focusrite-key ${style}`,
            style: 'margin-left: 6px;',
        });
    }

    _bindToggle(button, id) {
        button.connect('notify::checked', () => {
            if (this._syncing)
                return;
            this._set(id, button.checked ? 'on' : 'off');
        });
    }

    _onSlider() {
        if (this._syncing)
            return;
        const pct = String(Math.round(this._slider.value * 100));
        this._hpLabel.text = `${pct}%`;
        if (this._hpTimer)
            GLib.source_remove(this._hpTimer);
        this._hpTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 120, () => {
            this._hpTimer = 0;
            this._set('hp', pct);
            return GLib.SOURCE_REMOVE;
        });
    }

    _onNameAppeared() {
        Gio.DBusProxy.new_for_bus(
            Gio.BusType.SESSION,
            Gio.DBusProxyFlags.NONE,
            null,
            BUS,
            PATH,
            IFACE,
            null,
            (_obj, res) => {
                try {
                    this._proxy = Gio.DBusProxy.new_for_bus_finish(res);
                } catch (e) {
                    log(`Focusrite Control: ${e}`);
                    this._proxy = null;
                    this._applyOffline();
                    return;
                }
                this._signal = this._proxy.connect('g-signal', (_proxy, _sender, signal, params) => {
                    if (signal !== 'StateChanged')
                        return;
                    try {
                        this._apply(JSON.parse(unpackString(params)));
                    } catch (e) {
                        log(`Focusrite Control state: ${e}`);
                    }
                });
                this._refresh();
            }
        );
    }

    _onNameVanished() {
        this._dropProxy();
        this._applyOffline();
    }

    _dropProxy() {
        if (this._proxy && this._signal) {
            this._proxy.disconnect(this._signal);
            this._signal = 0;
        }
        this._proxy = null;
    }

    _refresh() {
        if (!this._proxy)
            return;
        this._proxy.call(
            'GetState',
            null,
            Gio.DBusCallFlags.NO_AUTO_START,
            1500,
            null,
            (proxy, res) => {
                try {
                    const reply = proxy.call_finish(res);
                    this._apply(JSON.parse(unpackString(reply)));
                } catch (e) {
                    log(`Focusrite Control GetState: ${e}`);
                }
            }
        );
    }

    _set(id, value) {
        if (!this._proxy)
            return;
        // Wczytanie profilu rusza też transmisję. Dłuższy limit, żeby menu zdążyło.
        const timeout = id === 'preset' ? 8000 : 1500;
        this._proxy.call(
            'SetControl',
            new GLib.Variant('(ss)', [id, value]),
            Gio.DBusCallFlags.NO_AUTO_START,
            timeout,
            null,
            (proxy, res) => {
                try {
                    proxy.call_finish(res);
                } catch (e) {
                    log(`Focusrite Control SetControl: ${e}`);
                    this._refresh();
                }
            }
        );
    }

    _open() {
        if (this._proxy) {
            this._proxy.call(
                'Open',
                null,
                Gio.DBusCallFlags.NO_AUTO_START,
                1500,
                null,
                (proxy, res) => {
                    try {
                        proxy.call_finish(res);
                    } catch (e) {
                        log(`Focusrite Control Open: ${e}`);
                    }
                }
            );
            return;
        }
        const home = GLib.get_home_dir();
        const launcher = GLib.find_program_in_path('focusrite-monitor')
            || GLib.build_filenamev([home, '.local', 'bin', 'focusrite-monitor']);
        try {
            GLib.spawn_command_line_async(launcher);
        } catch (e) {
            log(`Focusrite Control launch: ${e}`);
        }
    }

    _apply(state) {
        this._syncing = true;
        try {
            if (!state || !state.connected) {
                this._applyOffline();
                return;
            }
            this._body.visible = true;
            this._persist.visible = true;
            this._title.text = state.name || 'Scarlett';
            const sync = state.sync ? ` · ${state.sync}` : '';
            const mon = state.monitor_l
                ? `Monitor ${state.monitor_l} / ${state.monitor_r}`
                : 'Scarlett';
            this._sub.text = `${mon}${sync}`;
            this._setChecked(this._phantom, !!state.phantom);
            this._setChecked(this._mute, !!state.hp_mute);
            this._persist.setToggleState(!!state.persist);
            const inputs = state.inputs || [];
            this._applyInput(this._in1, inputs[0]);
            this._applyInput(this._in2, inputs[1]);
            if (!this._hpTimer && typeof state.hp === 'number') {
                this._slider.value = Math.max(0, Math.min(1, state.hp / 100));
                this._hpLabel.text = `${Math.round(state.hp)}%`;
            }
            this._syncPresets(state.presets, state.preset);
            this._openItem.label.text = 'Otwórz Focusrite Control';
            if (state.phantom)
                this.add_style_class_name('focusrite-phantom-on');
            else
                this.remove_style_class_name('focusrite-phantom-on');
        } finally {
            this._syncing = false;
        }
    }

    _applyInput(row, data) {
        if (!data) {
            row.row.visible = false;
            return;
        }
        row.row.visible = true;
        this._setChecked(row.inst, !!data.inst);
        this._setChecked(row.air, !!data.air);
        this._setChecked(row.pad, !!data.pad);
    }

    _setChecked(button, on) {
        if (button.checked !== on)
            button.checked = on;
    }

    _syncPresets(names, active) {
        const list = Array.isArray(names)
            ? names.filter(name => typeof name === 'string' && name.length > 0)
            : [];
        const show = list.length > 0;
        this._presetSection.visible = show;
        this._presetBox.visible = show;
        const key = list.join('\n');
        if (key !== this._presetKey) {
            this._presetKey = key;
            this._clearBox(this._presetBox);
            this._presetButtons = list.map(name => {
                const button = new St.Button({
                    label: name,
                    style_class: 'focusrite-preset',
                    x_expand: true,
                    x_align: Clutter.ActorAlign.FILL,
                });
                button.connect('clicked', () => {
                    if (this._syncing)
                        return;
                    this._set('preset', name);
                });
                this._presetBox.add_child(button);
                return {name, button};
            });
        }
        const current = typeof active === 'string' ? active : '';
        for (const item of this._presetButtons) {
            if (item.name === current)
                item.button.add_style_class_name('focusrite-preset-active');
            else
                item.button.remove_style_class_name('focusrite-preset-active');
        }
    }

    _clearBox(box) {
        let child = box.get_first_child();
        while (child) {
            const next = child.get_next_sibling();
            child.destroy();
            child = next;
        }
    }

    _applyOffline() {
        this._syncing = true;
        try {
            this._title.text = 'Focusrite';
            this._sub.text = 'Program nie działa albo Scarlett jest odłączona.';
            this._body.visible = false;
            this._persist.visible = false;
            this._openItem.label.text = 'Uruchom Focusrite Control';
            this.remove_style_class_name('focusrite-phantom-on');
        } finally {
            this._syncing = false;
        }
    }

    shutdown() {
        if (this._hpTimer) {
            GLib.source_remove(this._hpTimer);
            this._hpTimer = 0;
        }
        if (this._watch) {
            Gio.DBus.unwatch_name(this._watch);
            this._watch = 0;
        }
        this._dropProxy();
    }
});

export default class FocusriteControlExtension extends Extension {
    enable() {
        this._indicator = new FocusriteIndicator();
        Main.panel.addToStatusArea(this.uuid, this._indicator);
    }

    disable() {
        this._indicator?.shutdown();
        this._indicator?.destroy();
        this._indicator = null;
    }
}
