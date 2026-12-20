#!/usr/bin/env python3
"""Render a single authorized source with reviewed cuts and timed phrase captions."""
import argparse
import json
import math
import shutil
import subprocess
from pathlib import Path

def run(cmd, **kwargs):
    return subprocess.run(cmd, check=True, **kwargs)

def probe(path):
    return json.loads(run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(path)], capture_output=True, text=True).stdout)

def num(v):
    if isinstance(v, bool) or not isinstance(v,(int,float)) or not math.isfinite(v):
        raise ValueError('Time and focus values must be finite numbers')
    return float(v)

def validate(plan, duration):
    cuts=[]
    offset=0.0
    last=0.0
    for cut in plan['cuts']:
        a,b=num(cut['start']),num(cut['end'])
        if a < last or b <= a or b > duration + 0.001 or b-a < 0.1:
            raise ValueError('Cuts must be ordered, nonoverlapping, inside the source and at least 0.1s')
        b=min(b,duration)
        cuts.append((a,b,offset))
        offset += b-a
        last=b
    if not cuts:
        raise ValueError('At least one cut is required')
    captions=[]
    last=0.0
    for cue in plan.get('captions',[]):
        a,b=num(cue['start']),num(cue['end'])
        t=cue['text']
        if a < last or b <= a or b > duration+0.001 or not isinstance(t,str) or not t.strip() or len(t)>100:
            raise ValueError('Invalid caption: must be chronological, short and inside source')
        last=b
        kept=[(s,e,o) for s,e,o in cuts if a>=s-0.0001 and b<=e+0.0001]
        if kept:
            s,e,o=kept[0]
            captions.append((o+max(0,a-s),o+min(b,e)-s,t.strip()))
        elif any(a<e and b>s for s,e,o in cuts):
            raise ValueError('Caption crosses a cut; revise source timing at a word boundary')
    focus=num(plan.get('focus_x',0.5))
    if not 0<=focus<=1:
        raise ValueError('focus_x must be between zero and one')
    return cuts,captions,focus,offset

def timecode(seconds, ass=False):
    units=round(seconds*(100 if ass else 1000))
    scale=100 if ass else 1000
    h,units=divmod(units,3600*scale)
    m,units=divmod(units,60*scale)
    s,frac=divmod(units,scale)
    return f'{h}:{m:02}:{s:02}.{frac:02}' if ass else f'{h:02}:{m:02}:{s:02},{frac:03}'

def clean_ass(text):
    return text.replace('\\','／').replace('{','｛').replace('}','｝').replace('\r','').replace('\n',r'\N')

def write_captions(cues,out):
    srt='\n\n'.join(f'{i}\n{timecode(a)} --> {timecode(b)}\n{t}' for i,(a,b,t) in enumerate(cues,1))
    (out/'captions.srt').write_text(srt+('\n' if srt else ''),encoding='utf-8')
    header="""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,64,&H00F4F8FF,&H0039A8FF,&H001B1714,&H001B1714,-1,0,0,0,100,100,0,0,1,5,1,2,105,150,355,1
Style: Accent,DejaVu Sans,64,&H0047B4FF,&H00FFFFFF,&H001B1714,&H001B1714,-1,0,0,0,100,100,0,0,1,5,1,2,105,150,355,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events='\n'.join(f'Dialogue: 0,{timecode(a,True)},{timecode(b,True)},{("Accent" if i%3==0 else "Default")},,0,0,0,,{clean_ass(t)}' for i,(a,b,t) in enumerate(cues,1))
    (out/'captions.ass').write_text(header+events+'\n',encoding='utf-8')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,required=True)
    p.add_argument('--plan',type=Path,required=True)
    p.add_argument('--out-dir',type=Path,required=True)
    p.add_argument('--preview',action='store_true')
    args=p.parse_args()
    try:
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise ValueError('FFmpeg and FFprobe are required')
        src=args.source.resolve(strict=True)
        meta=probe(src)
        if not any(s['codec_type']=='video' for s in meta['streams']) or not any(s['codec_type']=='audio' for s in meta['streams']):
            raise ValueError('Source must contain video and audio')
        duration=float(meta['format']['duration'])
        plan=json.loads(args.plan.read_text(encoding='utf-8'))
        cuts,cues,focus,length=validate(plan,duration)
        out=args.out_dir.resolve()
        out.mkdir(parents=True,exist_ok=False)
        (out/'edit-plan.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        write_captions(cues,out)
        w,h=(360,640) if args.preview else (1080,1920)
        parts=[]
        for i,(a,b,_) in enumerate(cuts):
            parts.append(f'[0:v:0]trim=start={a}:end={b},setpts=PTS-STARTPTS[v{i}]')
            parts.append(f'[0:a:0]atrim=start={a}:end={b},asetpts=PTS-STARTPTS[a{i}]')
        pins=''.join(f'[v{i}][a{i}]' for i in range(len(cuts)))
        parts.append(f'{pins}concat=n={len(cuts)}:v=1:a=1[v][a]')
        video=f'[v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}:(iw-ow)*{focus}:(ih-oh)/2,setsar=1,fps=30'
        if cues:
            video+=',ass=captions.ass'
        parts.append(video+'[final]')
        run(['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-n','-i',str(src),'-filter_complex_threads','1','-filter_complex',';'.join(parts),'-map','[final]','-map','[a]','-c:v','libx264','-threads','2','-preset','fast','-crf','21','-pix_fmt','yuv420p','-c:a','aac','-b:a','128k','-movflags','+faststart','reel.mp4'],cwd=out)
        final=probe(out/'reel.mp4')
        actual=float(final['format']['duration'])
        v=next(s for s in final['streams'] if s['codec_type']=='video')
        if v['width']!=w or v['height']!=h or abs(actual-length)>0.2 or not any(s['codec_type']=='audio' for s in final['streams']):
            raise ValueError('Rendered output failed stream/duration checks')
        run(['ffmpeg','-v','error','-nostdin','-xerror','-i',str(out/'reel.mp4'),'-f','null','-'])
        print(f'Rendered {actual:.2f}s {w}x{h}, {len(cues)} captions; decode verified. Review visual framing and audio manually: {out}')
    except (ValueError,KeyError,TypeError,OSError,subprocess.CalledProcessError) as exc:
        p.exit(1,f'Error: {exc}\n')

if __name__=='__main__':
    main()
