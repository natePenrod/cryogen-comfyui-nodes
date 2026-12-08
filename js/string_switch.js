import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

// Cryogen String Switch frontend.
//
// The "selected" input is drawn by the CRYOGEN_STRING_SLOTS widget below: a strip of
// slot chips, an "incoming" pane (read-only, selectable) with the highlighted input's
// latest value, and Load / Undo buttons. The widget's value is the highlighted socket
// key ("string2"), so it is saved in the workflow and sent to Python like any widget.
//
// Where the incoming text comes from, without running anything:
//   - constant sources (String / String (Multiline) / Primitive) are read live from
//     their own widget;
//   - anything else shows the last value seen from a run, kept in
//     node.properties.cryogen_incoming so it survives reloading the workflow. A value is
//     "seen" when the switch passes it through, when a Preview as Text wired to the same
//     output runs, or via the Run button, which queues a partial run of just that source
//     (through a temporary Preview as Text) without touching anything downstream.
// Runs only ever update the incoming pane. The editor changes only when you type in it
// or press "Load into editor".

const NODE_NAME = "CryogenStringSwitch";
const SOCKET_PREFIX = "strings.";
const MODE_EDITOR = "editor text";
const CONSTANT_TYPES = new Set(["PrimitiveStringMultiline", "PrimitiveString", "PrimitiveNode"]);
const PANE_HEIGHT = 110;
const ROW_HEIGHT = 22;
const ROW_GAP = 3;
const HEADER_HEIGHT = 22;
const GAP = 4;

// Slot rows (at least one, for the "connect a string" hint) + header + pane.
function widgetHeight(rows) {
    const n = Math.max(1, rows);
    return n * ROW_HEIGHT + (n - 1) * ROW_GAP + GAP + HEADER_HEIGHT + GAP + PANE_HEIGHT + 8;
}

const SOURCE = {
    constant: { mark: "●", color: "#5fbf6a", text: "constant (live)" },
    run: { mark: "◐", color: "#5a9be6", text: "from last run" },
    none: { mark: "○", color: "#777", text: "not run yet" },
};

function getLink(graph, id) {
    if (id == null || !graph) return null;
    return graph.getLink?.(id) ?? graph.links?.get?.(id) ?? graph.links?.[id] ?? null;
}

// The node + output slot that really produce a link's value, skipping legacy Reroutes.
function originOf(graph, linkId) {
    let link = getLink(graph, linkId);
    for (let hops = 0; link && hops < 32; hops++) {
        const origin = graph.getNodeById?.(link.origin_id);
        if (!origin) return null;
        if (origin.type !== "Reroute") return { node: origin, slot: link.origin_slot };
        link = getLink(graph, origin.inputs?.[0]?.link);
    }
    return null;
}

function originNode(node, input) {
    return originOf(node.graph, input?.link)?.node ?? null;
}

function notify(severity, summary, detail) {
    const toast = app.extensionManager?.toast;
    if (toast?.add) toast.add({ severity, summary, detail, life: 6000 });
    else if (severity === "error") alert(`${summary}: ${detail}`);
}

function constantValue(origin) {
    if (!origin || !CONSTANT_TYPES.has(origin.type)) return undefined;
    if (origin.inputs?.some((inp) => inp.link != null)) return undefined; // value fed from elsewhere
    const widget = origin.widgets?.find((w) => w.name === "value") ?? origin.widgets?.[0];
    return typeof widget?.value === "string" ? widget.value : undefined;
}

function makeButton(label, title) {
    const b = document.createElement("button");
    b.textContent = label;
    b.title = title;
    b.style.cssText = `
        padding: 2px 8px; font: 11px sans-serif; border-radius: 3px; cursor: pointer;
        background: #2b2b2b; color: #ddd; border: 1px solid #555; white-space: nowrap;
    `;
    return b;
}

function buildSlotsWidget(node, inputName) {
    node.properties = node.properties ?? {};
    let selected = "";
    let undo = null; // { previous, loaded } after a Load, until the editor is changed
    let lastSignature = "";
    let rowCount = 1;

    const root = document.createElement("div");
    root.style.cssText = `
        display: flex; flex-direction: column; gap: 4px; width: 100%; height: 100%;
        box-sizing: border-box; font: 11px sans-serif; color: #ccc;
    `;

    const strip = document.createElement("div");
    strip.style.cssText = `display: flex; flex-direction: column; gap: ${ROW_GAP}px; flex: 0 0 auto;`;

    const header = document.createElement("div");
    header.style.cssText = `display: flex; gap: 6px; align-items: center; flex: 0 0 ${HEADER_HEIGHT}px;`;
    const caption = document.createElement("div");
    caption.style.cssText = "flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #999;";
    const loadBtn = makeButton("Load into editor ↓", "Replace the editor text with the incoming text.");
    const undoBtn = makeButton("Undo", "Put back the editor text from before the last Load.");
    const runBtn = makeButton("Run ▶", "Run only this input's source (and what it needs) to see its text. Nothing downstream of the switch runs, and the editor is not changed.");
    header.append(caption, runBtn, undoBtn, loadBtn);
    let probe = null; // { id, key } while a Run is queued

    const pane = document.createElement("textarea");
    pane.readOnly = true;
    pane.spellcheck = false;
    pane.style.cssText = `
        flex: 0 0 ${PANE_HEIGHT}px; resize: none; box-sizing: border-box; width: 100%;
        padding: 4px 6px; font: 11px monospace; color: #bbb; background: #161616;
        border: 1px solid #333; border-radius: 3px; outline: none;
    `;
    root.append(strip, header, pane);

    // Keep canvas shortcuts (Ctrl+A/C, Delete) inside the pane instead of the graph.
    for (const ev of ["keydown", "keyup", "copy"]) pane.addEventListener(ev, (e) => e.stopPropagation());

    const widget = node.addDOMWidget(inputName, "CRYOGEN_STRING_SLOTS", root, {
        getValue: () => selected,
        setValue: (v) => { selected = typeof v === "string" ? v : ""; refresh(true); },
        hideInPanel: true,
    });
    widget.computeSize = (w) => [w, widgetHeight(rowCount)];

    const cache = () => (node.properties.cryogen_incoming ??= {});
    const textWidget = () => node.widgets?.find((w) => w.name === "text");
    const editorMode = () => node.widgets?.find((w) => w.name === "output")?.value === MODE_EDITOR;
    const editorEl = () => {
        const w = textWidget();
        return w?.element ?? w?.inputEl ?? null;
    };

    function slots() {
        return (node.inputs ?? [])
            .filter((inp) => inp.name?.startsWith(SOCKET_PREFIX) && inp.link != null)
            .map((inp, i) => {
                const key = inp.name.slice(SOCKET_PREFIX.length);
                const from = originOf(node.graph, inp.link);
                const origin = from?.node ?? null;
                const live = constantValue(origin);
                const cached = cache()[key];
                let value = null;
                let source = SOURCE.none;
                if (live !== undefined) {
                    value = live;
                    source = SOURCE.constant;
                } else if (cached && origin && String(cached.origin) === String(origin.id)) {
                    value = cached.value;
                    source = SOURCE.run;
                }
                const label = inp.label || origin?.title || `#${i + 1}`;
                return { key, label, value, source, origin, originSlot: from?.slot };
            });
    }

    // Grow the node when slots are added so the editor isn't squeezed; never shrink it.
    function resizeFor(rows) {
        const n = Math.max(1, rows);
        if (n === rowCount) return;
        rowCount = n;
        const min = node.computeSize?.();
        if (min && node.size && min[1] > node.size[1]) node.setSize?.([node.size[0], min[1]]);
        node.setDirtyCanvas?.(true, true);
    }

    function select(key) {
        if (selected === key) return;
        selected = key;
        node.setDirtyCanvas?.(true, true);
        app.graph?.change?.();
        refresh(true);
    }

    function refresh(force = false) {
        const list = slots();
        if (list.length && !list.some((s) => s.key === selected)) {
            selected = list[0].key;
        }
        const current = list.find((s) => s.key === selected) ?? null;
        const toEditor = editorMode();

        const signature = JSON.stringify([selected, toEditor, list.map((s) => [s.key, s.label, s.source.mark, (s.value ?? "").slice(0, 60)])]);
        if (force || signature !== lastSignature) {
            lastSignature = signature;
            strip.replaceChildren();
            if (!list.length) {
                const hint = document.createElement("span");
                hint.textContent = "Connect a string to an input to add a slot.";
                hint.style.cssText = `color: #777; line-height: ${ROW_HEIGHT}px; padding-left: 4px;`;
                strip.append(hint);
            }
            for (const s of list) {
                const row = document.createElement("button");
                const isSel = s.key === selected;
                const preview = (s.value ?? "").replace(/\s+/g, " ").trim();
                const mark = document.createElement("span");
                mark.textContent = s.source.mark;
                mark.style.cssText = `color: ${s.source.color}; flex: 0 0 auto;`;
                const label = document.createElement("span");
                label.textContent = s.label;
                label.style.cssText = "flex: 0 1 auto; overflow: hidden; text-overflow: ellipsis;";
                const snippet = document.createElement("span");
                snippet.textContent = preview || s.source.text;
                snippet.style.cssText = `
                    flex: 1 1 0; min-width: 0; overflow: hidden; text-overflow: ellipsis;
                    text-align: right; color: #777;
                `;
                row.append(mark, label, snippet);
                row.title = `${s.label} - ${s.source.text}${preview ? "\n\n" + preview.slice(0, 300) : ""}`;
                row.style.cssText = `
                    display: flex; gap: 6px; align-items: center; width: 100%; box-sizing: border-box;
                    height: ${ROW_HEIGHT}px; padding: 0 8px; font: 11px sans-serif; cursor: pointer;
                    white-space: nowrap; text-align: left; border-radius: 4px;
                    color: ${isSel ? "#fff" : "#bbb"};
                    background: ${isSel ? (toEditor ? "#2f3540" : "#1f4f86") : "#222"};
                    border: 1px solid ${isSel ? "#4a9eff" : "#3a3a3a"};
                `;
                row.addEventListener("click", () => select(s.key));
                strip.append(row);
            }
            resizeFor(list.length);
        }

        const text = current?.value ?? "";
        if (pane.value !== text) pane.value = text;
        pane.placeholder = current
            ? "Not run yet. Press Run ▶ to run just this input's source, or run a Preview as Text wired to the same output."
            : "";
        caption.textContent = current
            ? `incoming · ${current.label} · ${current.source.text}${toEditor ? "" : " · → output"}`
            : "incoming";
        caption.title = caption.textContent;

        const canRun = !!current && current.source !== SOURCE.constant && !probe;
        runBtn.disabled = !canRun;
        runBtn.textContent = probe ? "Running…" : "Run ▶";
        runBtn.style.opacity = canRun ? "1" : "0.4";
        runBtn.style.cursor = canRun ? "pointer" : "default";

        loadBtn.disabled = current?.value == null;
        loadBtn.style.opacity = loadBtn.disabled ? "0.4" : "1";
        loadBtn.style.cursor = loadBtn.disabled ? "default" : "pointer";

        const editorText = textWidget()?.value ?? "";
        if (undo && editorText !== undo.loaded) undo = null;
        undoBtn.style.display = undo ? "" : "none";

        // Show which box feeds the output.
        pane.style.borderColor = toEditor ? "#333" : "#4a9eff";
        const el = editorEl();
        if (el?.style) el.style.outline = toEditor ? "1px solid #4a9eff" : "";
    }

    loadBtn.addEventListener("click", () => {
        const current = slots().find((s) => s.key === selected);
        const w = textWidget();
        if (current?.value == null || !w) return;
        undo = { previous: w.value ?? "", loaded: current.value };
        w.value = current.value;
        w.callback?.(w.value);
        node.setDirtyCanvas?.(true, true);
        refresh(true);
    });
    undoBtn.addEventListener("click", () => {
        const w = textWidget();
        if (!undo || !w) return;
        w.value = undo.previous;
        w.callback?.(w.value);
        undo = null;
        node.setDirtyCanvas?.(true, true);
        refresh(true);
    });

    runBtn.addEventListener("click", async () => {
        const key = selected;
        if (runBtn.disabled || !key) return;
        try {
            const { output, workflow } = await app.graphToPrompt();
            const source = output?.[String(node.id)]?.inputs?.[SOCKET_PREFIX + key];
            if (!Array.isArray(source)) {
                notify("warn", "Cryogen String Switch", "Couldn't find this input's source to run (is the switch inside a subgraph, or the source bypassed?).");
                return;
            }
            const id = `cryogen_probe_${node.id}`;
            output[id] = { class_type: "PreviewAny", inputs: { source }, _meta: { title: "Cryogen String Switch probe" } };
            probe = { id, key };
            refresh(true);
            const res = await api.queuePrompt(0, { output, workflow }, { partialExecutionTargets: [id] });
            if (probe?.id === id) probe.promptId = res?.prompt_id ?? null;
        } catch (e) {
            probe = null;
            refresh(true);
            notify("error", "Cryogen String Switch: run failed", e?.message ?? String(e));
        }
    });

    function receive(key, value) {
        const from = originOf(node.graph, node.inputs?.find((inp) => inp.name === SOCKET_PREFIX + key)?.link);
        cache()[key] = { value, origin: from?.node?.id ?? null };
        refresh(true);
    }

    // Every slot wired to this exact output gets the value: same wire source, same text.
    function fillSameOutput(originId, originSlot, value) {
        for (const s of slots()) {
            if (s.origin && s.source !== SOURCE.constant && s.origin.id === originId && s.originSlot === originSlot) {
                receive(s.key, value);
            }
        }
    }

    // A value seen for one slot (Run ▶ or pass-through) also fills its same-output twins.
    function receiveSlot(key, value) {
        const s = slots().find((x) => x.key === key);
        if (s?.origin) fillSameOutput(s.origin.id, s.originSlot, value);
        else receive(key, value);
    }

    node._cryogenStringSwitch = {
        refresh,
        receive: receiveSlot,
        // Text shown by some node that just ran (Preview as Text, or our Run probe).
        observe(nodeId, text) {
            if (probe && nodeId === probe.id) {
                const { key } = probe;
                probe = null;
                receiveSlot(key, text);
                return;
            }
            const preview = node.graph?.getNodeById?.(nodeId) ?? node.graph?.getNodeById?.(Number(nodeId));
            if (preview?.type !== "PreviewAny") return;
            // A slot updates only when the exact output it's wired to runs: here, slots wired
            // to this preview's own output. Its upstream nodes may have run too, but slots
            // wired to them are left alone so updates never depend on run direction.
            fillSameOutput(preview.id, 0, text);
        },
        // A Run that never produced output (error, interrupted, nothing to run).
        clearProbe(promptId, promptFailed) {
            if (!probe || !probe.promptId || probe.promptId !== promptId) return;
            probe = null;
            refresh(true);
            if (promptFailed) notify("warn", "Cryogen String Switch", "The Run didn't produce any text; see the queue for errors.");
        },
    };

    // Constants are read live, and labels/connections change without events we can
    // rely on, so poll cheaply; refresh() only touches the DOM when something changed.
    const timer = setInterval(() => {
        if (!node.graph) return;
        refresh();
    }, 400);
    const onRemoved = node.onRemoved;
    node.onRemoved = function () {
        clearInterval(timer);
        return onRemoved?.apply(this, arguments);
    };

    requestAnimationFrame(() => refresh(true));
    return widget;
}

function switchNodes() {
    const graphs = new Set([app.graph, app.canvas?.graph].filter(Boolean));
    const found = [];
    for (const g of graphs) for (const n of g.nodes ?? g._nodes ?? []) if (n.type === NODE_NAME) found.push(n);
    return found;
}

app.registerExtension({
    name: "Cryogen.StringSwitch",

    setup() {
        api.addEventListener("executed", ({ detail }) => {
            const text = detail?.output?.text?.[0];
            if (typeof text !== "string" || detail?.node == null) return;
            for (const n of switchNodes()) n._cryogenStringSwitch?.observe(String(detail.node), text);
        });
        // Release a pending Run if its prompt errors or finishes without reaching the probe.
        for (const type of ["execution_error", "execution_interrupted", "execution_success"]) {
            api.addEventListener(type, ({ detail }) => {
                for (const n of switchNodes()) n._cryogenStringSwitch?.clearProbe(detail?.prompt_id, type !== "execution_success");
            });
        }
    },

    getCustomWidgets() {
        return {
            CRYOGEN_STRING_SLOTS(node, inputName) {
                return { widget: buildSlotsWidget(node, inputName) };
            },
        };
    },

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE_NAME) return;

        const onExecuted = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (message) {
            onExecuted?.apply(this, arguments);
            const item = message?.cryogen_incoming?.[0];
            if (item && typeof item.key === "string") this._cryogenStringSwitch?.receive(item.key, item.value ?? "");
        };

        const onConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            const r = onConfigure?.apply(this, arguments);
            requestAnimationFrame(() => this._cryogenStringSwitch?.refresh(true));
            return r;
        };
    },
});
