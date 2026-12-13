"""Bridge the workspace transcript to the skill's visual pipeline only."""
import argparse
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('video')
    parser.add_argument('--output-dir', required=True)
    parser.add_argument('--skill-scripts', required=True)
    parser.add_argument('--selection-input', required=True)
    parser.add_argument('--public-upload-consent', action='store_true')
    args = parser.parse_args()
    if not args.public_upload_consent:
        parser.error('精选片段需要明确同意临时公网托管。')
    source = json.loads(Path(args.selection_input).read_text(encoding='utf-8'))
    if not source.get('segments'):
        parser.error('精选片段需要工作台已有的时间戳转写。')
    output = Path(args.output_dir)
    segments = output / 'workspace-transcript.jsonl'
    segments.write_text('\n'.join(json.dumps(item, ensure_ascii=False) for item in source['segments']), encoding='utf-8')
    sys.path.insert(0, args.skill_scripts)
    from vision.pipeline import run_vision
    result = run_vision(
        Path(args.video), output, backend='longcat', mode='agent-clips',
        model='LongCat-2.5', video_model='LongCat-2.5', profile='knowledge',
        transcript_segments_path=segments, caption=source.get('caption', ''),
        max_clips=4, max_clip_seconds=90, max_total_clip_seconds=180,
        video_concurrency=2, upload_confirmed=True, interactive=False,
    )
    print(json.dumps({'output_dir': str(output), 'vision': result}, ensure_ascii=False))


if __name__ == '__main__':
    main()
