from comfy_api.latest import io


def dedupe_csv(text: str, separator: str = ",", joiner: str = ", ", case_insensitive: bool = True) -> tuple[str, int]:
    """Split on separator, trim items, drop empties and duplicates (first one wins, order kept).

    Returns (joined string, number of items removed as duplicates).
    """
    seen = set()
    kept = []
    removed = 0
    items = text.split(separator) if separator else [text]
    for raw in items:
        item = raw.strip()
        if not item:
            continue
        key = item.casefold() if case_insensitive else item
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        kept.append(item)
    return joiner.join(kept), removed


class CryogenCsvDedupeNode(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(
            node_id="CryogenCsvDedupe",
            display_name="Cryogen CSV Deduplicate",
            category="cryogen",
            description=(
                "Remove duplicate items from a separated string (e.g. a comma-separated tag "
                "list). Items are trimmed, empty items dropped, and the first occurrence of "
                "each item is kept in its original order."
            ),
            inputs=[
                io.String.Input("text", multiline=True, tooltip="Type the list here or connect a string."),
                io.String.Input("separator", default=",", tooltip="Character(s) the input items are split on."),
                io.String.Input("joiner", default=", ", tooltip="Text placed between items in the output."),
                io.Boolean.Input(
                    "case_insensitive",
                    default=True,
                    tooltip="Treat items that differ only in capitalisation as duplicates.",
                ),
            ],
            outputs=[
                io.String.Output("text", display_name="text"),
                io.Int.Output("removed", display_name="removed", tooltip="Number of duplicates removed."),
            ],
        )

    @classmethod
    def execute(cls, text, separator, joiner, case_insensitive) -> io.NodeOutput:
        result, removed = dedupe_csv(text, separator, joiner, case_insensitive)
        return io.NodeOutput(result, removed)
