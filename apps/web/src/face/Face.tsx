import { useEffect, useId, useState } from 'react';
import { useMotion } from '../motion';
import { FACES, type EyeShape, type FaceName, type WebFaceParams } from './expressions';

interface FaceProps {
  face: FaceName;
  /** Mouth opening for received speech, from 0 (resting) to 1. */
  mouthLevel?: number;
  /** Accessible name. Without it the face is decoration next to a text that says the same. */
  label?: string;
  /** Position inside another drawing. */
  frame?: { x: number; y: number; width: number; height: number };
}

const EYE_X = 60;
const EYE_Y = 50;

/**
 * Pebbo's glowing screen face. Every eye is one stroke and every mouth one outline with the same
 * commands, so the browser can melt one expression into the next.
 */
export function Face({ face: name, mouthLevel = 0, label, frame }: FaceProps) {
  const face = FACES[name];
  const { reduced } = useMotion();
  const lids = useBlink(face.eyes === 'open' && !face.otherEye && !reduced);
  const wandering = useIdleGaze(name === 'neutral' && !reduced);
  const glow = `glow-${useId()}`;
  const gaze = { x: face.gaze.x + wandering.x, y: face.gaze.y + wandering.y };
  const other = face.otherEye ?? { shape: face.eyes, scale: face.eyeScale };

  return (
    <svg className="face" viewBox="0 0 200 120" data-face={name} {...frame} {...(label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true })}>
      <defs>
        <filter id={glow} x="-30%" y="-30%" width="160%" height="160%">
          <feGaussianBlur stdDeviation="3" result="blur" />
          <feMerge>
            <feMergeNode in="blur" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
      </defs>
      <g filter={`url(#${glow})`}>
        <g className="face-features" style={{ transform: `translate(${gaze.x}px, ${gaze.y}px)` }}>
          <Eye x={EYE_X} shape={face.eyes} scale={face.eyeScale} shut={lids === 'both'} />
          <Eye x={200 - EYE_X} shape={other.shape} scale={other.scale} shut={lids !== 'open'} mirrored />
          <Cheek x={EYE_X - 21} face={face} />
          <Cheek x={200 - EYE_X + 21} face={face} mirrored />
          {/* Swap paths at the boundary so the expression transition cannot prolong speech. */}
          {mouthLevel > 0
            ? <Mouth key="speech" shape="open" level={mouthLevel} />
            : <Mouth key="expression" shape={face.mouth} />}
        </g>
        <Sign face={name} />
      </g>
    </svg>
  );
}

interface EyeProps {
  x: number;
  shape: EyeShape;
  scale: number;
  shut: boolean;
  mirrored?: boolean;
}

/** Drawn for the eye on the left; the other one is its mirror image. */
const EYES: Record<EyeShape, { d: string; width: number }> = {
  open: { d: 'M 0 -8 Q 0 0 0 8', width: 23 },
  happy: { d: 'M -17 8 Q 0 -20 17 8', width: 7.5 },
  closed: { d: 'M -16 -1 Q 0 13 16 -1', width: 6.5 },
  flat: { d: 'M -12 -3 Q 0 0 12 4', width: 11 },
  sad: { d: 'M -15 7 Q 4 9 15 -6', width: 6.5 },
};

function Eye({ x, shape, scale, shut, mirrored = false }: EyeProps) {
  const { d, width } = EYES[shape];
  return (
    <g transform={`translate(${x} ${EYE_Y}) scale(${mirrored ? -1 : 1} 1)`}>
      <path className="eye" d={d} strokeWidth={width} style={{ transform: `scale(${scale}, ${shut ? 0.1 : scale})` }} />
    </g>
  );
}

function Cheek({ x, face, mirrored = false }: { x: number; face: WebFaceParams; mirrored?: boolean }) {
  return (
    <g transform={`translate(${x} ${EYE_Y + 25}) scale(${mirrored ? -1 : 1} 1)`}>
      <ellipse className="blush" rx="14" ry="7.5" style={{ opacity: face.blush * 0.6 }} />
      <path className="blush-lines" d="M -5 -5 l -4 9 M 2 -5 l -4 9 M 9 -5 l -4 9" style={{ opacity: face.blushLines ? 1 : 0 }} />
    </g>
  );
}

interface MouthParams {
  /** Half of the width. */
  half: number;
  /** Height of the corners. */
  corners: number;
  /** How far the upper lip bends on the left and on the right. */
  upper: [number, number];
  lower: [number, number];
}

const line = (half: number, corners: number, left: number, right = left): MouthParams => ({
  half,
  corners,
  upper: [left, right],
  lower: [left, right],
});
const opening = (half: number, corners: number, upper: number, lower: number): MouthParams => ({
  half,
  corners,
  upper: [upper, upper],
  lower: [lower, lower],
});

const MOUTHS: Record<WebFaceParams['mouth'], MouthParams> = {
  smile: line(13, -3, 9),
  flat: line(9, 0, 0),
  frown: line(12, 5, -7),
  wavy: line(15, 1, -14, 14),
  grin: opening(15, -5, -2, 24),
  open: opening(16, -6, -4, 30),
  o: opening(8, 1, -13, 14),
  small: opening(5, 0, -3, 7),
};

/** The mouth in the middle of a spoken syllable. */
function spoken(level: number): MouthParams {
  const loud = Math.min(1, level);
  return opening(10 + loud * 5, -2 - loud * 2, -3 - loud * 3, 5 + loud * 24);
}

function Mouth({ shape, level }: { shape: WebFaceParams['mouth']; level?: number }) {
  const { half, corners, upper, lower } = level === undefined ? MOUTHS[shape] : spoken(level);
  const bend = half * 0.75;
  const d =
    `M ${-half} ${corners} C ${-bend} ${upper[0]}, ${bend} ${upper[1]}, ${half} ${corners} ` +
    `C ${bend} ${lower[1]}, ${-bend} ${lower[0]}, ${-half} ${corners} Z`;
  const depth = corners * 0.25 + lower[0] * 0.75;
  const isOpen = lower[0] - upper[0] > 14;
  return (
    <g transform="translate(100 82)">
      <path className={upper[0] === lower[0] ? 'mouth mouth-line' : 'mouth'} data-speaking={level !== undefined} d={d} />
      <ellipse className="tongue" cy={depth - 4} rx={half * 0.45} ry="3.6" style={{ opacity: isOpen ? 1 : 0 }} />
    </g>
  );
}

/** A small sign on the screen, so no state depends on colour or movement alone. */
function Sign({ face }: { face: FaceName }) {
  switch (face) {
    case 'sleeping':
      return (
        <g className="sign sign-sleeping">
          <path d="M 143 26 h 8 l -8 9 h 8" />
          <path d="M 158 12 h 6 l -6 7 h 6" />
        </g>
      );
    case 'listening':
      return (
        <g className="sign sign-listening">
          <path d="M 24 40 q -7 11 0 22 M 176 40 q 7 11 0 22" />
          <path d="M 14 34 q -10 17 0 34 M 186 34 q 10 17 0 34" />
        </g>
      );
    case 'thinking':
      return (
        <g className="sign sign-thinking">
          <circle cx="145" cy="20" r="2.4" />
          <circle cx="155" cy="17" r="3" />
          <circle cx="167" cy="17" r="3.8" />
        </g>
      );
    case 'muted':
      return (
        <g className="sign sign-muted">
          <path d="M 97 13 a 3 3 0 0 1 6 0 v 6 a 3 3 0 0 1 -6 0 z M 92.5 18 a 7.5 7.5 0 0 0 15 0 M 100 25.5 v 3 M 91 9 l 18 18" />
        </g>
      );
    case 'offline':
      return (
        <g className="sign sign-offline">
          <path d="M 90 14 q 10 -8 20 0 M 94 19.5 q 6 -4.5 12 0 M 100 25 v 0.1 M 91 8 l 18 19" />
        </g>
      );
    default:
      return null;
  }
}

type Lids = 'open' | 'both' | 'one';

/** Blinks at random moments. Now and then it is a wink. */
function useBlink(enabled: boolean): Lids {
  const [lids, setLids] = useState<Lids>('open');
  useEffect(() => {
    if (!enabled) return;
    let timeout = 0;
    const schedule = () => {
      timeout = window.setTimeout(() => {
        const wink = Math.random() < 0.08;
        setLids(wink ? 'one' : 'both');
        timeout = window.setTimeout(
          () => {
            setLids('open');
            schedule();
          },
          wink ? 320 : 130,
        );
      }, 2200 + Math.random() * 3800);
    };
    schedule();
    return () => {
      window.clearTimeout(timeout);
      setLids('open');
    };
  }, [enabled]);
  return enabled ? lids : 'open';
}

const AHEAD = { x: 0, y: 0 };

/** Lets the eyes wander while nothing happens. */
function useIdleGaze(enabled: boolean): { x: number; y: number } {
  const [gaze, setGaze] = useState(AHEAD);
  useEffect(() => {
    if (!enabled) return;
    const interval = window.setInterval(() => {
      setGaze(Math.random() < 0.5 ? AHEAD : { x: (Math.random() - 0.5) * 16, y: (Math.random() - 0.5) * 8 });
    }, 2800);
    return () => {
      window.clearInterval(interval);
      setGaze(AHEAD);
    };
  }, [enabled]);
  return enabled ? gaze : AHEAD;
}
