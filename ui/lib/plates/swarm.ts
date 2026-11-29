// A floor's swarms: the conversations that ran sub-agents, as dots on a line of
// time, each with its sub-agents hanging beneath it on a thread (a sub-agent is the
// grain turned 45 degrees, a diamond). Kept by key, as the plates are.
import type { Frame } from '../../app.contract.d.ts';
import { mono, type C2 } from './ink';
import { alpha, oreColour, type Palette } from './palette';

export interface SwarmGeo {
  width: number;
  height: number;
  parents: { x: number; r: number; ore: string; children: { r: number; ore: string }[] }[];
  /** Labels along the time line: the first and last day. */
  from: string;
  to: string;
}

export const SWARM_TOP = 14;
export const SWARM_PITCH = 7;
/** Children past this many fold into a count. */
export const SWARM_FOLD = 12;

export const swarms = new Map<number, SwarmGeo>();
let next = 1;

/** Keep a swarm figure and answer its key. */
export function keepSwarm(g: SwarmGeo): number {
  const key = next++;
  swarms.set(key, g);
  if (swarms.size > 24) swarms.delete(swarms.keys().next().value!);
  return key;
}

export function drawSwarm(c: C2, p: Palette, g: SwarmGeo, f: Frame): void {
  c.clearRect(0, 0, f.width, f.height);
  const base = SWARM_TOP;
  c.fillStyle = p.line;
  c.fillRect(0, base, g.width, 1);
  c.font = mono(9.5);
  c.fillStyle = p.inkMute;
  c.textBaseline = 'alphabetic';
  c.textAlign = 'left';
  c.fillText(g.from, 0, 9);
  c.textAlign = 'right';
  c.fillText(g.to, g.width, 9);
  for (const s of g.parents) {
    const shown = s.children.slice(0, SWARM_FOLD);
    const end = base + 4 + shown.length * SWARM_PITCH;
    c.fillStyle = alpha(p.inkFaint, 0.9);
    c.fillRect(Math.round(s.x) - 0.5, base, 1, end - base);
    shown.forEach((child, i) => {
      const y = base + 6 + (i + 0.5) * SWARM_PITCH;
      const r = child.r;
      c.save();
      c.translate(s.x, y);
      c.rotate(Math.PI / 4);
      c.fillStyle = oreColour(p, child.ore);
      c.fillRect(-r, -r, 2 * r, 2 * r);
      c.restore();
    });
    if (s.children.length > SWARM_FOLD) {
      c.font = mono(9);
      c.fillStyle = p.inkMute;
      c.textAlign = 'center';
      c.fillText(`+${s.children.length - SWARM_FOLD}`, s.x, end + 14);
    }
    c.beginPath();
    c.arc(s.x, base, s.r, 0, Math.PI * 2);
    c.fillStyle = oreColour(p, s.ore);
    c.fill();
    c.strokeStyle = p.raised;
    c.lineWidth = 1;
    c.stroke();
  }
}
