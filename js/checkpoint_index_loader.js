import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

// Cryogen Checkpoint By Index frontend:
//   - refills the 'checkpoint' dropdown from /cryogen/checkpoint_list whenever
//     'directory' or 'include_subfolders' changes (and once when the node appears);
//   - when 'index' is 0 or more, moves the dropdown to the file that index will load,
//     so you can see it before running;
//   - shows what the last run loaded on a status line, kept in node.properties.

const NODE_NAME = "CryogenCheckpointByIndex";
const STATUS_HEIGHT = 24;

app.registerExtension({
    name: "Cryogen.CheckpointByIndex",

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE_NAME) return;

        const onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const r = onNodeCreated?.apply(this, arguments);
            const node = this;
            const widget = (name) => node.widgets?.find((w) => w.name === name);
            let names = [];
            let fetchTimer = null;
            let fetchSeq = 0;

            // Status line. The frontend sizes DOM widgets from getMinHeight/getMaxHeight.
            const box = document.createElement("div");
            box.style.cssText = `
                width: 100%; height: ${STATUS_HEIGHT}px; line-height: ${STATUS_HEIGHT}px;
                box-sizing: border-box; padding: 0 6px; font: 11px sans-serif; color: #9a9a9a;
                background: #1a1a1a; border-radius: 3px; white-space: nowrap; overflow: hidden;
                text-overflow: ellipsis; user-select: text;
            `;
            node.addDOMWidget("loaded_display", "CRYOGEN_LOADED", box, {
                hideInPanel: true,
                serialize: false,
                getMinHeight: () => STATUS_HEIGHT,
                getMaxHeight: () => STATUS_HEIGHT,
            });
            const showStatus = (text) => {
                box.textContent = text || "The loaded checkpoint appears here after a run.";
                box.title = text || "";
            };
            showStatus(node.properties?.last_loaded);

            // With index >= 0, point the dropdown at the file that index loads.
            const followIndex = () => {
                const idx = widget("index")?.value;
                const combo = widget("checkpoint");
                if (!combo || !names.length || typeof idx !== "number" || idx < 0) return;
                combo.value = names[idx % names.length];
                node.setDirtyCanvas?.(true, true);
            };

            const refreshList = async () => {
                const seq = ++fetchSeq;
                const directory = widget("directory")?.value ?? "";
                const sub = widget("include_subfolders")?.value ?? true;
                try {
                    const res = await api.fetchApi(
                        `/cryogen/checkpoint_list?directory=${encodeURIComponent(directory)}&include_subfolders=${sub}`);
                    const data = await res.json();
                    if (seq !== fetchSeq) return; // a newer request superseded this one
                    names = data.names ?? [];
                    const combo = widget("checkpoint");
                    if (combo) {
                        combo.options.values = names;
                        if (names.length && !names.includes(combo.value)) combo.value = names[0];
                    }
                    if (data.error) showStatus(data.error);
                    else if (!names.length) showStatus("No .safetensors/.ckpt files in that folder.");
                    else showStatus(node.properties?.last_loaded);
                    followIndex();
                } catch (e) {
                    console.warn("Cryogen Checkpoint By Index: couldn't list checkpoints", e);
                }
            };
            const scheduleRefresh = () => {
                clearTimeout(fetchTimer);
                fetchTimer = setTimeout(refreshList, 400); // wait for typing to pause
            };

            const hook = (name, fn) => {
                const w = widget(name);
                if (!w) return;
                const cb = w.callback;
                w.callback = function () {
                    const out = cb?.apply(this, arguments);
                    fn();
                    return out;
                };
            };
            hook("directory", scheduleRefresh);
            hook("include_subfolders", refreshList);
            hook("index", followIndex);

            node._cryogenCheckpoint = { refreshList, showStatus };
            requestAnimationFrame(refreshList);
            return r;
        };

        const onConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            const r = onConfigure?.apply(this, arguments);
            // Saved widget values are restored now; list the saved directory.
            requestAnimationFrame(() => this._cryogenCheckpoint?.refreshList());
            return r;
        };

        const onExecuted = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (message) {
            onExecuted?.apply(this, arguments);
            const text = message?.cryogen_checkpoint?.[0];
            if (text === undefined) return;
            this.properties = this.properties ?? {};
            this.properties.last_loaded = text;
            this._cryogenCheckpoint?.showStatus(text);
            // When index came from a wired input, show which file it picked.
            const loaded = message?.cryogen_checkpoint_name?.[0];
            const combo = this.widgets?.find((w) => w.name === "checkpoint");
            const idx = this.widgets?.find((w) => w.name === "index");
            const wired = this.inputs?.find((i) => i.name === "index")?.link != null;
            if (loaded && combo && (wired || (idx?.value ?? -1) >= 0)) {
                combo.value = loaded;
                this.setDirtyCanvas?.(true, true);
            }
        };
    },
});
