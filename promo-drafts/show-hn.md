Title: Show HN: Film-narrator – an open-source movie-recap pipeline where every step is editable

Body (first comment):

I built this because every "one-click AI movie recap" tool I tried produced unusable videos. When the AI misread a scene, you couldn't fix just that scene. You had to rerun the whole thing and pray.

So I inverted it: film-narrator (https://github.com/gmajp/film-narrator, MIT) turns a movie into an editable production line in your browser.

Flow: create project -> upload film -> shot extraction -> subtitle OCR -> character research -> structured screenplay -> narration script -> voiceover + auto edit -> final video.

At each stage the AI drafts, you review and edit inline, then confirm. The screenplay is a list of editable scene entries; if the voiceover desyncs from the picture, you nudge a timestamp, you don't rerun the pipeline. Everything runs locally except your own LLM and TTS API keys.

Stack: Python, React, FFmpeg. There's a full demo recap of "Arrival" and a 2-minute intro video in the releases.

Tradeoffs I know about: two API keys required, ffmpeg needs libass, and it's young. Happy to answer questions.
