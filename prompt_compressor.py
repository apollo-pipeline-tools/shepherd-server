from pathlib import Path
from llmlingua import PromptCompressor

compressor = PromptCompressor(
    model_name="microsoft/llmlingua-2-xlm-roberta-large-meetingbank",
    use_llmlingua2=True,
)


def compress_project_context(md_files):
    contexts = []

    for file in md_files:
        content = Path(file).read_text(encoding="utf-8")

        # Preserve file identity and boundaries.
        contexts.append(f"DOCUMENT: {Path(file).name}\n\n{content}")

    result = compressor.compress_prompt_llmlingua2(
        context=contexts,
        rate=0.8,
        target_token=-1,
        use_context_level_filter=False,
        use_token_level_filter=True,
        force_tokens=[
            "ShepherdClient",
            "shepherd_sdk",
            "SimpleJWT",
            "requests.Session",
            "associated_files",
            "Idempotency-Key",
            "generate-path",
            "files/register/",
            "files/upload/",
            "versions/",
            "commits/",
            "taskstatuses/",
            "sha256",
            "Python 3.9",
            "Maya",
            "Nuke",
            "DCC",
            "DRF",
        ],
        force_reserve_digit=True,
        drop_consecutive=False,
    )

    return {
        "compressed": result["compressed_prompt"],
        "original_tokens": result["origin_tokens"],
        "compressed_tokens": result["compressed_tokens"],
        "ratio": result["ratio"],
        "sections": result.get("compressed_prompt_list"),
    }


files = [
    "CLAUDE.md",
    "apollo_maya.md",
    "instructions.md",
]

result = compress_project_context(files)

print("Original:", result["original_tokens"])
print("Compressed:", result["compressed_tokens"])
print("Ratio:", result["ratio"])

Path("compressed_context.md").write_text(
    result["compressed"],
    encoding="utf-8",
)
