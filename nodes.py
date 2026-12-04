class CryogenExampleNode:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "text": ("STRING", {"default": "hello", "multiline": True}),
            }
        }

    RETURN_TYPES = ("STRING",)
    FUNCTION = "run"
    CATEGORY = "cryogen"

    def run(self, text):
        return (text,)


NODE_CLASS_MAPPINGS = {
    "CryogenExampleNode": CryogenExampleNode,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "CryogenExampleNode": "Cryogen Example Node",
}
