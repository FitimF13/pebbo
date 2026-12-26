import { useId, type CSSProperties } from 'react';
import { Face } from './face/Face';
import type { FaceName, Mode } from './face/expressions';
import { useMotion } from './motion';

interface RobotProps {
  mode: Mode;
  face: FaceName;
  level: number;
  mouthLevel: number | undefined;
  speaking: boolean;
  label: string;
}

/** How loud Pebbo looks while it speaks with less motion: clearly speaking, but still. */
const STILL_LEVEL = 0.5;

/** Holes of the speaker, in rows inside an ellipse as in the concept art. */
const SPEAKER_HOLES = [-3, -2, -1, 0, 1, 2, 3].flatMap((row) => {
  const y = row * 8;
  const shift = row % 2 === 0 ? 0 : 4.75;
  return Array.from({ length: 13 }, (_, index) => ({ x: (index - 6) * 9.5 + shift, y })).filter(
    ({ x }) => (x / 50) ** 2 + (y / 27) ** 2 < 1,
  );
});

/**
 * Pebbo's body from the concept art: a stack of pebbles with a screen, wing fins and a light ring.
 * `data-mode` moves the parts and sets the light, see styles/robot.css.
 */
export function Robot({ mode, face, level, mouthLevel, speaking, label }: RobotProps) {
  const id = useId();
  const { reduced } = useMotion();
  const cream = `cream-${id}`;
  const plum = `plum-${id}`;
  const screen = `screen-${id}`;
  const soft = `soft-${id}`;
  const halo = `halo-${id}`;
  const shown = reduced ? STILL_LEVEL : level;
  const style = { '--level': speaking ? shown.toFixed(2) : '0' } as CSSProperties;

  return (
    <svg className="robot" data-mode={mode} style={style} viewBox="0 0 400 440" preserveAspectRatio="xMidYMax meet" role="img" aria-label={label}>
      <defs>
        <radialGradient id={cream} cx="0.36" cy="0.2" r="0.95">
          <stop offset="0" className="cream-light" />
          <stop offset="0.55" className="cream-mid" />
          <stop offset="1" className="cream-shade" />
        </radialGradient>
        <radialGradient id={plum} cx="0.36" cy="0.1" r="1">
          <stop offset="0" className="plum-light" />
          <stop offset="0.55" className="plum-mid" />
          <stop offset="1" className="plum-shade" />
        </radialGradient>
        <radialGradient id={screen} cx="0.5" cy="0.1" r="1">
          <stop offset="0" stopColor="#332a3d" />
          <stop offset="0.6" stopColor="#17131c" />
          <stop offset="1" stopColor="#0f0c13" />
        </radialGradient>
        <filter id={soft} x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="9" />
        </filter>
        <filter id={halo} x="-60%" y="-300%" width="220%" height="700%">
          <feGaussianBlur stdDeviation="14" />
        </filter>
      </defs>

      <ellipse className="ground" cx="200" cy="425" rx="150" ry="13" filter={`url(#${soft})`} />

      <path fill={`url(#${plum})`} d="M 62 386 C 60 350 118 338 200 338 C 282 338 340 350 338 386 C 336 422 282 432 200 432 C 118 432 64 422 62 386 Z" />
      <ellipse className="ring-halo" cx="200" cy="352" rx="128" ry="22" filter={`url(#${halo})`} />
      <ellipse className="ring" cx="200" cy="341" rx="113" ry="22" />
      <ellipse className="ring-core" cx="200" cy="339.5" rx="110" ry="20" />

      <g className="upper">
        <Wing cream={cream} side="left" />
        <Wing cream={cream} side="right" />
        <path fill={`url(#${cream})`} d="M 86 302 C 84 260 132 238 200 238 C 268 238 316 260 314 302 C 312 340 262 349 200 349 C 138 349 88 340 86 302 Z" />
        <path className="torso-light" d="M 88 312 C 96 342 146 349 200 349 C 254 349 304 342 312 312 C 296 328 254 334 200 334 C 146 334 104 328 88 312 Z" />
        <g className="speaker" transform="translate(200 300)">
          {SPEAKER_HOLES.map(({ x, y }) => (
            <circle key={`${x}:${y}`} cx={x} cy={y} r="2.7" />
          ))}
        </g>

        <g className="head">
          <ellipse className="neck" cx="200" cy="258" rx="104" ry="13" filter={`url(#${soft})`} />
          <path fill={`url(#${cream})`} d="M 66 184 C 62 118 124 82 200 82 C 276 82 338 118 334 184 C 330 244 276 264 200 264 C 124 264 70 244 66 184 Z" />
          <g className="mics">
            <circle cx="168" cy="111" r="3.4" />
            <circle cx="189" cy="109" r="3.4" />
            <circle cx="211" cy="109" r="3.4" />
            <circle cx="232" cy="111" r="3.4" />
          </g>
          <path className="bezel" d="M 92 184 C 92 134 134 122 200 122 C 266 122 308 134 308 184 C 308 234 266 246 200 246 C 134 246 92 234 92 184 Z" />
          <path fill={`url(#${screen})`} d="M 97 184 C 97 138 137 127 200 127 C 263 127 303 138 303 184 C 303 230 263 241 200 241 C 137 241 97 230 97 184 Z" />
          <path className="reflection" d="M 118 150 C 134 136 164 133 196 133 C 164 140 140 148 124 166 C 116 170 112 158 118 150 Z" />
          <Face face={face} mouthLevel={mouthLevel} frame={{ x: 104, y: 126, width: 192, height: 115.2 }} />

          <g className="cap">
            <path fill={`url(#${plum})`} d="M 114 72 C 102 36 150 4 208 3 C 266 2 302 36 290 72 C 284 92 244 97 202 97 C 160 97 120 92 114 72 Z" />
            <g className="sparks">
              <path d="M 176 44 L 186 62" />
              <path d="M 205 32 V 57" />
              <path d="M 234 44 L 224 62" />
            </g>
          </g>
        </g>
      </g>
    </svg>
  );
}

function Wing({ cream, side }: { cream: string; side: 'left' | 'right' }) {
  return (
    <g transform={side === 'left' ? 'translate(98 276)' : 'translate(302 276) scale(-1 1)'}>
      <g className="wing">
        <path fill={`url(#${cream})`} d="M 6 6 C -8 -34 -62 -68 -88 -52 C -110 -38 -92 -4 -64 8 C -72 26 -52 42 -30 34 C -12 28 4 20 6 6 Z" />
        <path className="wing-light" d="M -80 -43 C -60 -46 -32 -26 -22 -8 C -42 -6 -76 -20 -80 -43 Z" />
        <path className="wing-light" d="M -55 18 C -44 9 -28 8 -17 12 C -22 24 -44 30 -55 18 Z" />
      </g>
      <ellipse className="hinge" cx="0" cy="8" rx="9" ry="14" />
    </g>
  );
}
