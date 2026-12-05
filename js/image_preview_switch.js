import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const SLOT_COUNT = 5;
const NODE_CLASS = "CryogenImagePreviewSwitch";

// Minimum preview panel height; node cannot be shrunk below slots + this.
const MIN_PREVIEW_H = 60;
// Default preview panel height for newly created nodes.
const DEFAULT_PREVIEW_H = 240;

// Slot-area layout, in canvas units. Every size is computed from the node width
// and written onto the DOM explicitly; nothing is measured back from the DOM.
// (Measuring fed transient DOM sizes during drags back into the node layout.)
const DOM_MARGIN = 10;   // DOM widget wrapper margin (BaseDOMWidgetImpl.DEFAULT_MARGIN)
const PAD = 4;           // slotRoot padding, and the gap between preview and slots
const GAP = 4;           // gap between cards, and between card row and save row
const CARD_BORDER = 2;
const CARD_PAD_X = 3;
const CARD_PAD_Y = 4;
const CARD_GAP = 3;      // between thumbnail and button row
const BTN_H = 22;
const SAVE_H = 24;
const MIN_TAB = 24;

function slotLayout(nodeWidth) {
    const inner = nodeWidth - DOM_MARGIN * 2 - PAD * 2;
    const cardW = (inner - GAP * (SLOT_COUNT - 1)) / SLOT_COUNT;
    const tab = Math.max(MIN_TAB, Math.floor(cardW - CARD_BORDER * 2 - CARD_PAD_X * 2));
    const cardH = tab + CARD_BORDER * 2 + CARD_PAD_Y * 2 + CARD_GAP + BTN_H;
    return { tab, height: PAD + cardH + GAP + SAVE_H + PAD };
}

// All node state lives in node.properties — no Python-side widgets to hide.
// node.properties is serialized automatically by LiteGraph in the workflow JSON
// and read by Python via extra_pnginfo["workflow"]["nodes"][id]["properties"].

// The Python node deliberately returns its snapshot signal under a
// "cryo_preview" key, NOT "images" — ComfyUI's core frontend auto-injects
// its own native preview widget into node.widgets for any node whose output
// has an "images" field (re-checked every draw frame from a reactive output
// store), and that widget would fight our custom onDrawForeground panel for
// the same space. Using a non-standard key avoids triggering it entirely.

app.registerExtension({
    name: "Cryogen.ImagePreviewSwitch",

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE_CLASS) return;

        const onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const r = onNodeCreated?.apply(this, arguments);
            setupNode(this);
            return r;
        };

        // Workflows saved before an output was added keep their old output list on
        // load; append the missing ones (the backend maps outputs by index).
        const outputTypes = nodeData.output ?? [];
        const outputNames = nodeData.output_name ?? [];

        // onConfigure fires when a workflow is loaded and restores node.properties.
        const onConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function (config) {
            onConfigure?.apply(this, arguments);
            this._ipsConfigured = true;
            for (let i = this.outputs?.length ?? 0; i < outputTypes.length; i++) {
                this.addOutput(outputNames[i] ?? `output ${i}`, outputTypes[i]);
            }
            this._ipsRefreshFromProperties?.();
        };

        const onConnectionsChange = nodeType.prototype.onConnectionsChange;
        nodeType.prototype.onConnectionsChange = function (type, slotIndex, _connected, _linkInfo) {
            onConnectionsChange?.apply(this, arguments);
            // Widget inputs also live in node.inputs, so map by name, not index.
            const match = type === 1 && /^image_(\d+)$/.exec(this.inputs?.[slotIndex]?.name ?? "");
            if (match && this._ipsOnConnectionChange) {
                setTimeout(() => this._ipsOnConnectionChange(Number(match[1]) - 1), 50);
            }
        };

        const onResize = nodeType.prototype.onResize;
        nodeType.prototype.onResize = function (size) {
            onResize?.apply(this, arguments);
            this._ipsOnResize?.();
        };

        // Reserve room for the preview panel so the node can't be resized over it.
        const computeSize = nodeType.prototype.computeSize;
        nodeType.prototype.computeSize = function (out) {
            const size = computeSize.apply(this, arguments);
            size[1] += MIN_PREVIEW_H + PAD;
            return size;
        };

        const onExecuted = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (message) {
            onExecuted?.apply(this, arguments);
            if (this._ipsOnExecuted) {
                this._ipsOnExecuted(
                    message?.newly_locked ?? [],
                    message?.cryo_preview ?? [],
                    message?.auto_saved ?? [],
                );
            }
        };
    },
});

function setupNode(node) {
    if (!node.properties) node.properties = {};

    // ── Property accessors ────────────────────────────────────────────────────
    const getProp = (key, def) => node.properties[key] ?? def;
    const setProp = (key, val) => { node.properties[key] = val; };

    const getSelectedIndex = () => getProp("selected_index", 0);
    const setSelectedIndex = (v) => setProp("selected_index", v);
    const getLock = (i) => getProp(`lock_${i + 1}`, 0);
    const setLock = (i, v) => setProp(`lock_${i + 1}`, v);
    const getLockFile = (i) => getProp(`lock_file_${i + 1}`, "");
    const setLockFile = (i, v) => setProp(`lock_file_${i + 1}`, v);

    let selectedIndex = getSelectedIndex();
    let previewImgObj = null;   // loaded Image; null = show label text
    let previewText = "Connect an image loader to a slot";

    // Tracks whether the active slot has a fresh temp snapshot on disk from
    // the last execution (written by Python on every resolved run). Only the
    // selected slot is ever resolved (lazy inputs), so this only ever applies
    // to selectedIndex — reset on reconnect since the old snapshot no longer
    // reflects the new upstream.
    const snapshotted = new Array(SLOT_COUNT).fill(false);
    const snapshotFilename = (index) => `cryo_switch_${node.id}_slot${index + 1}.png`;

    // Slot-area height and tab size follow from node width alone (slotLayout).
    let layout = slotLayout(node.size[0]);
    let appliedWidth = null;
    let growPending = false;

    // ── Canvas drawing ────────────────────────────────────────────────────────
    // The preview image is drawn directly on the canvas (not a DOM element) so
    // it remains visible at any zoom level. ComfyUI hides DOM elements at low
    // zoom, but canvas drawing is always rendered.
    //
    // onDrawForeground runs after the grey node body is painted, so the preview
    // draws on top of it. (onDrawBackground runs before, and gets covered.)
    //
    // Preview fills all vertical space below the slot buttons. As the user
    // resizes the node, node.size[1] changes and the preview scales with it.
    node.onDrawForeground = function (ctx) {
        if (this.flags?.collapsed) return;
        if (!slotsWidget) return;

        // The DOM overlay sizes itself from widget.width when set; anything that
        // writes one (e.g. another surface rendering this widget) must not stick.
        if (slotsWidget.width !== undefined) slotsWidget.width = undefined;

        // Catches every width change (resize, load, programmatic setSize), whether
        // or not onResize fired.
        applyLayout();

        // In new ComfyUI, last_y is never written — use widget.y instead.
        // The DomWidget wrapper applies a DOM_MARGIN on each side, so the
        // slotRoot's visual bottom is at slotsWidget.y + DOM_MARGIN + layout.height.
        const px = PAD;
        const py = previewTop();
        const pw = this.size[0] - PAD * 2;
        const ph = this.size[1] - py - PAD;

        // Widening makes the tabs taller; grow the node so the preview keeps its minimum.
        if (ph < MIN_PREVIEW_H && !growPending) {
            growPending = true;
            requestAnimationFrame(() => {
                growPending = false;
                const minH = previewTop() + MIN_PREVIEW_H + PAD;
                if (node.size[1] < minH) {
                    node.setSize([node.size[0], minH]);
                    app.graph?.setDirtyCanvas(true, true);
                }
            });
        }

        if (pw < 4 || ph < MIN_PREVIEW_H / 2) return;

        ctx.save();

        ctx.fillStyle = "#1a1a1a";
        if (ctx.roundRect) {
            ctx.beginPath();
            ctx.roundRect(px, py, pw, ph, 4);
            ctx.fill();
        } else {
            ctx.fillRect(px, py, pw, ph);
        }

        if (previewImgObj?.complete && previewImgObj.naturalWidth > 0) {
            const scale = Math.min(pw / previewImgObj.naturalWidth, ph / previewImgObj.naturalHeight);
            const dw = previewImgObj.naturalWidth * scale;
            const dh = previewImgObj.naturalHeight * scale;
            const dx = px + (pw - dw) / 2;
            const dy = py + (ph - dh) / 2;
            try {
                ctx.drawImage(previewImgObj, dx, dy, dw, dh);
            } catch (_) {}
        } else {
            ctx.fillStyle = "#555";
            ctx.font = "11px sans-serif";
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText(previewText, px + pw / 2, py + ph / 2);
        }

        ctx.restore();
    };

    // ── DOM: slot controls ────────────────────────────────────────────────────
    const slotRoot = document.createElement("div");
    slotRoot.style.cssText = `
        display: flex;
        flex-direction: column;
        gap: ${GAP}px;
        padding: ${PAD}px;
        box-sizing: border-box;
        width: 100%;
        overflow: hidden;
        font-family: sans-serif;
        background: transparent;
    `;

    const slotRow = document.createElement("div");
    slotRow.style.cssText = `display: flex; gap: ${GAP}px; width: 100%; flex-shrink: 0;`;

    const slots = Array.from({ length: SLOT_COUNT }, (_, i) => buildSlot(i));
    slots.forEach((s) => slotRow.appendChild(s.el));
    slotRoot.appendChild(slotRow);

    const saveRow = document.createElement("div");
    saveRow.style.cssText = `display: flex; height: ${SAVE_H}px; flex-shrink: 0; padding: 0 2px; box-sizing: border-box;`;
    const saveBtn = document.createElement("button");
    saveBtn.textContent = "Save";
    saveBtn.style.cssText = `
        flex: 1;
        height: 100%;
        padding: 0;
        font-size: 10px;
        background: #1e1e1e;
        color: #333;
        border: 1px solid #3a3a3a;
        border-radius: 2px;
        cursor: default;
    `;
    saveBtn.disabled = true;
    saveRow.appendChild(saveBtn);
    slotRoot.appendChild(saveRow);

    // hideInPanel: the selection side panel otherwise renders this widget too, and
    // in doing so writes its own width (~311px) and y=0 onto this shared widget
    // object, which shrinks the on-canvas DOM to the panel's width.
    const slotsWidget = node.addDOMWidget("ips_slots", "IPS_SLOTS", slotRoot, { hideInPanel: true });

    // computedHeight = computeSize()[1] + 4  (ComfyUI adds 4)
    // wrapper CSS height = computedHeight - 2*DOM_MARGIN
    // For the wrapper to exactly fit slotRoot (layout.height):
    //   computeSize()[1] = layout.height + 2*DOM_MARGIN - 4
    // Uses the node's current width, not `w` (LiteGraph passes its minimum width).
    slotsWidget.computeSize = (w) => [w, slotLayout(node.size[0]).height + DOM_MARGIN * 2 - 4];

    function previewTop() {
        const widgetY = slotsWidget.y || (LiteGraph.NODE_TITLE_HEIGHT || 30);
        return widgetY + DOM_MARGIN + layout.height + PAD;
    }

    // Writes the width-derived sizes onto the DOM. Cheap no-op unless the width changed.
    function applyLayout() {
        if (node.size[0] === appliedWidth) return;
        appliedWidth = node.size[0];
        layout = slotLayout(appliedWidth);
        slotRoot.style.height = `${layout.height}px`;
        for (const s of slots) s.topArea.style.height = `${layout.tab}px`;
        node.setDirtyCanvas?.(true, true);
    }

    // New nodes (not ones restored from a workflow) start with a roomy preview.
    requestAnimationFrame(() => {
        if (node._ipsConfigured) return;
        applyLayout();
        node.setSize([node.size[0], Math.max(node.size[1], previewTop() + DEFAULT_PREVIEW_H + PAD)]);
    });

    // ── Slot builder ──────────────────────────────────────────────────────────
    function buildSlot(index) {
        const el = document.createElement("div");
        el.style.cssText = `
            flex: 1;
            display: flex;
            flex-direction: column;
            align-items: stretch;
            gap: ${CARD_GAP}px;
            cursor: pointer;
            border: ${CARD_BORDER}px solid #333;
            border-radius: 4px;
            padding: ${CARD_PAD_Y}px ${CARD_PAD_X}px;
            box-sizing: border-box;
            flex-basis: 0;
            min-width: 0;
        `;

        // Container holds both thumb and label, absolutely stacked. applyLayout()
        // sets its height to the card's inner width, so the tabs are square and
        // grow as the node widens; every card stays the same height regardless
        // of lock state.
        const topArea = document.createElement("div");
        topArea.style.cssText = `
            position: relative;
            width: 100%;
            height: ${layout.tab}px;
            flex-shrink: 0;
            border-radius: 2px;
            overflow: hidden;
            background: #111;
        `;

        const thumb = document.createElement("img");
        thumb.style.cssText = `
            position: absolute;
            inset: 0;
            width: 100%;
            height: 100%;
            object-fit: contain;
            display: none;
        `;

        const label = document.createElement("div");
        label.style.cssText = `
            position: absolute;
            inset: 0;
            display: flex;
            align-items: center;
            justify-content: center;
            color: #555;
            font-size: 13px;
            font-weight: bold;
            user-select: none;
        `;
        label.textContent = String(index + 1);

        topArea.appendChild(thumb);
        topArea.appendChild(label);

        const btnRow = document.createElement("div");
        btnRow.style.cssText = `display: flex; gap: 2px; width: 100%; height: ${BTN_H}px; flex-shrink: 0;`;

        const primaryBtn = document.createElement("button");
        primaryBtn.style.cssText = `
            flex: 1;
            height: 100%;
            padding: 0;
            font-size: 9px;
            background: #1e1e1e;
            color: #555;
            border: 1px solid #3a3a3a;
            border-radius: 2px;
            cursor: pointer;
            min-width: 0;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        `;

        const passBtn = document.createElement("button");
        passBtn.textContent = "Pass";
        passBtn.style.cssText = `
            flex: 0 0 auto;
            height: 100%;
            padding: 0 4px;
            font-size: 9px;
            background: #1e1e1e;
            color: #555;
            border: 1px solid #3a3a3a;
            border-radius: 2px;
            cursor: pointer;
            display: none;
        `;

        btnRow.appendChild(primaryBtn);
        btnRow.appendChild(passBtn);

        el.appendChild(topArea);
        el.appendChild(btnRow);

        el.addEventListener("click", (e) => {
            if (e.target !== primaryBtn && e.target !== passBtn) activateSlot(index);
        });
        primaryBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            handlePrimaryAction(index);
        });
        passBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            handleExitLockMode(index);
        });

        return { el, topArea, thumb, label, primaryBtn, passBtn };
    }

    // ── Slot state ────────────────────────────────────────────────────────────
    function getLockState(index) {
        const lock = getLock(index);
        const file = getLockFile(index);
        if (!lock) return "passthrough";
        return file ? "locked" : "pending";
    }

    function applySlotVisual(index) {
        const { el, thumb, label, primaryBtn, passBtn } = slots[index];
        const state = getLockState(index);
        const isSelected = index === selectedIndex;

        el.style.borderColor = isSelected ? "#4a9eff"
            : state === "locked" ? "#e6a817"
            : "#333";

        if (state === "locked") {
            const filename = getLockFile(index);
            thumb.src = `/view?filename=${encodeURIComponent(filename)}&type=input&t=${Date.now()}`;
            thumb.style.display = "block";
            label.style.display = "none";
            primaryBtn.disabled = false;
            primaryBtn.style.cursor = "pointer";

            const upstream = getUpstreamNode(index);
            const fileRef = upstream ? getUpstreamFileRef(upstream) : null;
            if (fileRef) {
                // File-based: Refresh re-captures the current file state.
                primaryBtn.textContent = "Refresh";
                primaryBtn.style.color = "#e6a817";
                primaryBtn.style.borderColor = "#8a6000";
                passBtn.style.display = "block";
            } else {
                // Computation node: Refresh has no meaning — only Unlock matters.
                primaryBtn.textContent = "Unlock";
                primaryBtn.style.color = "#aaa";
                primaryBtn.style.borderColor = "#3a3a3a";
                passBtn.style.display = "none";
            }
        } else if (state === "pending") {
            thumb.style.display = "none";
            thumb.src = "";
            label.style.display = "flex";
            label.style.color = isSelected ? "#4a9eff" : "#888";
            label.textContent = String(index + 1);
            primaryBtn.style.borderColor = "#3a3a3a";

            const upstream = getUpstreamNode(index);
            const fileRef = upstream ? getUpstreamFileRef(upstream) : null;
            if (fileRef || snapshotted[index]) {
                primaryBtn.textContent = "Capture";
                primaryBtn.style.color = "#aaa";
                primaryBtn.disabled = false;
                primaryBtn.style.cursor = "pointer";
            } else if (upstream) {
                primaryBtn.textContent = "Run graph";
                primaryBtn.style.color = "#555";
                primaryBtn.disabled = true;
                primaryBtn.style.cursor = "default";
            } else {
                primaryBtn.textContent = "No input";
                primaryBtn.style.color = "#444";
                primaryBtn.disabled = true;
                primaryBtn.style.cursor = "default";
            }
            passBtn.style.display = "block";
        } else {
            // passthrough
            thumb.style.display = "none";
            thumb.src = "";
            label.style.display = "flex";
            label.style.color = isSelected ? "#4a9eff" : "#555";
            label.textContent = String(index + 1);
            primaryBtn.style.borderColor = "#3a3a3a";
            passBtn.style.display = "none";

            const upstream = getUpstreamNode(index);
            const fileRef = upstream ? getUpstreamFileRef(upstream) : null;
            if (fileRef || snapshotted[index]) {
                // Already generated (or a static file) — locking captures
                // what's already there. It never triggers a new render, so
                // this is only ever enabled after generation, never before.
                primaryBtn.textContent = "Lock";
                primaryBtn.style.color = "#aaa";
                primaryBtn.disabled = false;
                primaryBtn.style.cursor = "pointer";
            } else if (upstream) {
                primaryBtn.textContent = "Generate first";
                primaryBtn.style.color = "#444";
                primaryBtn.disabled = true;
                primaryBtn.style.cursor = "default";
            } else {
                primaryBtn.textContent = "No input";
                primaryBtn.style.color = "#333";
                primaryBtn.disabled = true;
                primaryBtn.style.cursor = "default";
            }
        }
    }

    // ── Lock actions ──────────────────────────────────────────────────────────
    async function handlePrimaryAction(index) {
        if (getLockState(index) === "locked") {
            const upstream = getUpstreamNode(index);
            const fileRef = upstream ? getUpstreamFileRef(upstream) : null;
            if (!fileRef) {
                // Computation node showing "Unlock" — just exit lock mode.
                handleExitLockMode(index);
                return;
            }
            // File-based "Refresh" — clear file then re-capture from current state.
            setLockFile(index, "");
        }
        await enterOrCapture(index);
    }

    async function enterOrCapture(index) {
        const upstream = getUpstreamNode(index);
        if (!upstream) return;

        const fileRef = getUpstreamFileRef(upstream)
            ?? (snapshotted[index]
                ? { filename: snapshotFilename(index), subfolder: "", file_type: "temp" }
                : null);

        if (fileRef) {
            const { primaryBtn } = slots[index];
            const prevText = primaryBtn.textContent;
            primaryBtn.textContent = "•••";
            primaryBtn.disabled = true;

            try {
                const resp = await api.fetchApi("/cryogen/lock_file", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(fileRef),
                });
                const data = await resp.json();
                if (data.success) {
                    setLock(index, 1);
                    setLockFile(index, data.filename);
                    applySlotVisual(index);
                    if (index === selectedIndex) activateSlot(index);
                } else {
                    primaryBtn.textContent = prevText;
                    primaryBtn.disabled = false;
                    applySlotVisual(index);
                }
            } catch (err) {
                console.error("[CryogenImagePreviewSwitch] Capture error:", err);
                primaryBtn.textContent = prevText;
                primaryBtn.disabled = false;
                applySlotVisual(index);
            }
        } else {
            // Only reachable via Refresh on a locked slot with no current
            // snapshot (e.g. upstream reconnected since locking). The Lock
            // button itself is disabled until a snapshot exists, so this is
            // never how a fresh lock is created — only generated images get
            // locked, never the trigger for generating one.
            setLock(index, 1);
            setLockFile(index, "");
            applySlotVisual(index);
            activateSlot(index);
        }
    }

    function handleExitLockMode(index) {
        setLock(index, 0);
        setLockFile(index, "");
        applySlotVisual(index);
        if (index === selectedIndex) activateSlot(index);
    }

    // ── Save to output ────────────────────────────────────────────────────────
    function getSaveFileRef(index) {
        const state = getLockState(index);
        if (state === "locked") {
            const filename = getLockFile(index);
            return filename ? { filename, subfolder: "", file_type: "input" } : null;
        }
        if (snapshotted[index]) {
            return { filename: snapshotFilename(index), subfolder: "", file_type: "temp" };
        }
        const upstream = getUpstreamNode(index);
        return upstream ? getUpstreamFileRef(upstream) : null;
    }

    function updateSaveButton() {
        const fileRef = getSaveFileRef(selectedIndex);
        if (fileRef) {
            saveBtn.disabled = false;
            saveBtn.style.color = "#aaa";
            saveBtn.style.cursor = "pointer";
        } else {
            saveBtn.disabled = true;
            saveBtn.style.color = "#333";
            saveBtn.style.cursor = "default";
        }
    }

    saveBtn.addEventListener("click", async () => {
        const fileRef = getSaveFileRef(selectedIndex);
        if (!fileRef) return;

        saveBtn.textContent = "Saving…";
        saveBtn.disabled = true;

        try {
            const saveDirectory = node.widgets?.find((w) => w.name === "save_directory")?.value ?? "";
            const resp = await api.fetchApi("/cryogen/save_image", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ ...fileRef, save_directory: saveDirectory }),
            });
            const data = await resp.json();
            if (data.success) {
                saveBtn.textContent = "Saved ✓";
                saveBtn.title = data.path ?? "";
            } else {
                saveBtn.textContent = "Failed ✗";
                console.error("[CryogenImagePreviewSwitch] Save failed:", data.error);
            }
        } catch (err) {
            saveBtn.textContent = "Failed ✗";
            console.error("[CryogenImagePreviewSwitch] Save error:", err);
        }

        setTimeout(() => {
            saveBtn.textContent = "Save";
            updateSaveButton();
        }, 1500);
    });

    // ── Graph traversal helpers ───────────────────────────────────────────────
    // Widget inputs (auto_save, save_directory) also live in node.inputs, so find
    // slot sockets by name rather than index.
    function getSlotInput(slotIndex) {
        return node.inputs?.find((inp) => inp.name === `image_${slotIndex + 1}`);
    }

    function getUpstreamNode(slotIndex) {
        const input = getSlotInput(slotIndex);
        if (!input?.link) return null;
        const link = app.graph.links[input.link];
        if (!link) return null;
        return app.graph.getNodeById(link.origin_id) ?? null;
    }

    function getUpstreamFileRef(upstream) {
        for (const widget of (upstream.widgets ?? [])) {
            const val = widget.value;
            if (typeof val === "string" && /\.(png|jpe?g|gif|webp|bmp|tiff?)$/i.test(val)) {
                const parts = val.split("/");
                const filename = parts.pop();
                const subfolder = parts.join("/");
                return { filename, subfolder: subfolder || "", file_type: "input" };
            }
        }

        return null;
    }

    // ── Preview URL for a slot ────────────────────────────────────────────────
    async function getPreviewUrl(slotIndex) {
        const state = getLockState(slotIndex);

        if (state === "locked") {
            const filename = getLockFile(slotIndex);
            return `/view?filename=${encodeURIComponent(filename)}&type=input&t=${Date.now()}`;
        }

        // File-based upstreams (Load Image) are always read live from their
        // current widget value — no execution needed, so this must win over
        // any stale snapshot left from a previous run. Otherwise, once a slot
        // has executed even once, selecting a newly chosen file in the loader
        // would keep showing the old snapshot.
        const upstream = getUpstreamNode(slotIndex);
        const fileRef = upstream ? getUpstreamFileRef(upstream) : null;
        if (fileRef) {
            const params = new URLSearchParams({ filename: fileRef.filename, type: "input", t: Date.now() });
            if (fileRef.subfolder) params.set("subfolder", fileRef.subfolder);
            return `/view?${params}`;
        }

        // Computation nodes have no live file to read — fall back to the
        // last resolved snapshot, the only way those slots get a preview
        // without re-running the graph.
        if (snapshotted[slotIndex]) {
            return `/view?filename=${encodeURIComponent(snapshotFilename(slotIndex))}&type=temp&t=${Date.now()}`;
        }

        return null;
    }

    // ── Large preview ─────────────────────────────────────────────────────────
    function showLargePreview(url) {
        const img = new Image();
        img.onload = () => {
            previewImgObj = img;
            app.graph?.setDirtyCanvas(true, true);
        };
        img.onerror = () => {
            previewImgObj = null;
            previewText = "Failed to load preview";
            app.graph?.setDirtyCanvas(true, true);
        };
        img.src = url;
    }

    // ── Activate a slot ───────────────────────────────────────────────────────
    async function activateSlot(index) {
        selectedIndex = index;
        setSelectedIndex(index);

        slots.forEach((_, i) => applySlotVisual(i));

        previewImgObj = null;
        previewText = "Loading…";
        app.graph?.setDirtyCanvas(true, true);

        const url = await getPreviewUrl(index);
        if (url) {
            showLargePreview(url);
        } else {
            const state = getLockState(index);
            if (state === "pending") {
                const upstream = getUpstreamNode(index);
                const fileRef = upstream ? getUpstreamFileRef(upstream) : null;
                previewText = fileRef
                    ? `Slot ${index + 1} — click Capture to lock`
                    : upstream
                        ? `Slot ${index + 1} — run graph to capture`
                        : `Slot ${index + 1} — not connected`;
            } else {
                previewText = getSlotInput(index)?.link
                    ? "No image available"
                    : `Slot ${index + 1} — not connected`;
            }
            app.graph?.setDirtyCanvas(true, true);
        }
        updateSaveButton();
    }

    // ── Hooks ─────────────────────────────────────────────────────────────────
    node._ipsOnResize = applyLayout;

    node._ipsOnConnectionChange = (slotIndex) => {
        // Old snapshot no longer reflects whatever is now connected.
        snapshotted[slotIndex] = false;
        applySlotVisual(slotIndex);
        if (slotIndex === selectedIndex) activateSlot(slotIndex);
    };

    // Python sends [{slot, filename}] with 1-indexed slots to match slot
    // numbering. Only the active slot is ever resolved (lazy inputs), so
    // `images` (when present) always belongs to selectedIndex.
    node._ipsOnExecuted = (newlyLocked, images, autoSaved) => {
        if (autoSaved.length) {
            saveBtn.textContent = `Auto-saved ${autoSaved.join(", ")} ✓`;
            setTimeout(() => {
                saveBtn.textContent = "Save";
                updateSaveButton();
            }, 2000);
        }

        for (const { slot, filename } of newlyLocked) {
            setLockFile(slot - 1, filename);
            applySlotVisual(slot - 1);
        }

        if (images.some((img) => img.type === "temp")) {
            snapshotted[selectedIndex] = true;
        }

        const anySelected = newlyLocked.some(({ slot }) => slot - 1 === selectedIndex)
            || images.length > 0;
        if (anySelected) activateSlot(selectedIndex);
    };

    // Called from onConfigure after workflow load restores node.properties.
    node._ipsRefreshFromProperties = () => {
        selectedIndex = getSelectedIndex();
        slots.forEach((_, i) => applySlotVisual(i));
        activateSlot(selectedIndex);
    };

    // ── Init ──────────────────────────────────────────────────────────────────
    slots.forEach((_, i) => applySlotVisual(i));
    activateSlot(selectedIndex);
}
