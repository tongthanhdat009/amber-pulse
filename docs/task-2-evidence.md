# Task 2 verification

On December 17, 2026, both runs used `gemini-3.1-flash-lite` with the [OptiBot system instructions](../backend/app/config.py). Both cited [How to Use YouTube with OptiSigns](https://support.optisigns.com/hc/en-us/articles/360051014713-How-to-Use-YouTube-with-OptiSigns).

## Google AI Studio

The [Playground screenshot](ai-studio-youtube-file-search.jpg) shows the question, the function call, five steps, and the article URL. The Playground prompted for a function response. A Python script ran the question through Gemini File Search using the existing store.

The script matched Gemini's grounding references to the indexed documents in PostgreSQL. It rebuilt the corresponding Markdown chunks with [the same splitter used for upload](../backend/app/services/gemini_store.py). Browser automation passed the article URL, part number, and text of each chunk to Studio as JSON. Studio generated the answer.

```json
{
  "function": "searchOptiSignsDocs",
  "arguments": { "question": "How do I add a YouTube video?" },
  "retrieval": {
    "api": "models.generate_content",
    "tool": "file_search",
    "captured_utc": "2026-12-17T09:30:51+00:00",
    "grounding_chunk_count": 4,
    "grounding_support_indices": [[0,1], [1,2], [2], [2], [3,0]],
    "verified_article_id": 360051014713,
    "verified_parts": [1, 2, 3, 4]
  },
  "function_response_bytes": 11409,
  "function_response_sha256": "b4fe87ea13aa6242e95b41482d0a50204c9b78342dfd24d024a4f6ba9e95da49"
}
```

The JSON in the Playground matched the script's SHA-256 digest before and after submission. Rebuilding the response from the [public article snapshot](https://optibot.jadt.io.vn/api/articles/360051014713-how-to-use-youtube-with-optisigns) produced the same digest. The [earlier Playground test](ai-studio-youtube.jpg) used a manually supplied response.

## Direct Gemini File Search

For this independent run, the deployed [OptiBot answer function](../backend/app/services/assistant.py) sent one user message with an empty history. Gemini searched the configured store and returned three file citations. OptiBot verified them against PostgreSQL and displayed one article URL.

The following fields come from the SDK call and OptiBot's citation checks. Store and document resource IDs are omitted.

```json
{
  "started_utc": "2026-12-17T09:26:44+00:00",
  "completed_utc": "2026-12-17T09:26:49+00:00",
  "api": "interactions.create",
  "model": "gemini-3.1-flash-lite",
  "input": [{"type":"user_input","content":[{"type":"text","text":"How do I add a YouTube video?"}]}],
  "tool": "file_search",
  "store_count": 1,
  "status": "completed",
  "steps": ["file_search_call", "file_search_result", "thought", "model_output"],
  "file_citation_count": 3,
  "verified_files": [
    "360051014713-how-to-use-youtube-with-optisigns.part-0004.md",
    "360051014713-how-to-use-youtube-with-optisigns.part-0001.md",
    "360051014713-how-to-use-youtube-with-optisigns.part-0003.md"
  ],
  "article_sha256": "096463b33e539bf04daf2c338dfac1a2579b3d64d5e43da5f7b74bb75c0d1bdc",
  "article_url": "https://support.optisigns.com/hc/en-us/articles/360051014713-How-to-Use-YouTube-with-OptiSigns"
}
```

Follow the [local setup steps](../README.md) to index the articles, then run the same question. The CLI prints the answer and store inventory. Gemini can cite different parts on a later run.

```sh
python -m app.services.assistant "How do I add a YouTube video?"
```
