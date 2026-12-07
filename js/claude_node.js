import { app } from "../../scripts/app.js";

// Shows the token usage of the last Cryogen Claude run on the node itself. The text is
// also kept in node.properties so it survives reloading the workflow.
app.registerExtension({
    name: "Cryogen.Claude",

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "CryogenClaude") return;

        const onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const r = onNodeCreated?.apply(this, arguments);
            const box = document.createElement("div");
            box.style.cssText = `
                width: 100%;
                box-sizing: border-box;
                padding: 3px 6px;
                font: 10px sans-serif;
                line-height: 13px;
                color: #9a9a9a;
                background: #1a1a1a;
                border-radius: 3px;
                white-space: normal;
                overflow-wrap: anywhere;
                user-select: text;
            `;
            const widget = this.addDOMWidget("usage_display", "CRYOGEN_USAGE", box, { hideInPanel: true, serialize: false });
            widget.computeSize = (w) => [w, 44];
            this._cryogenUsageBox = box;
            this._cryogenShowUsage = (text) => {
                box.textContent = text || "Token usage appears here after a run.";
                box.title = text || "";
            };
            this._cryogenShowUsage(this.properties?.last_usage);
            return r;
        };

        const onConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            const r = onConfigure?.apply(this, arguments);
            this._cryogenShowUsage?.(this.properties?.last_usage);
            return r;
        };

        const onExecuted = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (message) {
            onExecuted?.apply(this, arguments);
            const text = message?.cryogen_usage?.[0];
            if (text === undefined) return;
            this.properties = this.properties ?? {};
            this.properties.last_usage = text;
            this._cryogenShowUsage?.(text);
        };
    },
});
