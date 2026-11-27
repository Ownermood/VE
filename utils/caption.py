import html


def format_video_caption(
    index: int,
    title: str,
    topic: str,
    batch_name: str,
    extracted_by: str,
    footer_url: str,
    footer_label: str,
) -> str:
    idx_str = f"{max(1, int(index)):03d}"
    clean_title = html.escape((title or "Untitled Lecture").strip())
    clean_topic = html.escape((topic or clean_title).strip())
    clean_batch = html.escape((batch_name or "Course Batch").strip())
    clean_by = html.escape((extracted_by or "CLAT OWNER").strip())
    clean_url = html.escape((footer_url or "https://t.me/CLAT_OWNER").strip(), quote=True)
    clean_label = html.escape((footer_label or "➥ 🌷 𝐂𝐋𝐀𝐓 𝐎𝐖𝐍𝐄𝐑 🌷").strip())

    return (
        f"Index: {idx_str}\n\n"
        f"Title: {clean_title}\n\n"
        f"Topic: {clean_topic}\n\n"
        f"Batch: {clean_batch}\n\n"
        f"Extracted By: {clean_by}\n\n"
        f'<a href="{clean_url}">{clean_label}</a>'
    )
