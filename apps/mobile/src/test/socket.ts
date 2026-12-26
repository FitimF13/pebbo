/**
 * A real WebSocket for tests with a relay on this computer. The network guard leaves no built-in one.
 * This one is made of `node:http`, so the guard checks every address before it connects.
 */
import { randomBytes } from 'node:crypto';
import { request } from 'node:http';
import type { Socket } from 'node:net';
import type { RelaySocket } from '../relay/line';

const [TEXT, BINARY, CLOSE, PING, PONG] = [1, 2, 8, 9, 10];

export function openSocket(url: string): RelaySocket {
  let stream: Socket | undefined;
  let over = false;
  const end = (code: number) => {
    if (over) return;
    over = true;
    stream?.destroy();
    asking.destroy();
    socket.onclose?.({ code });
  };
  const write = (kind: number, content: Uint8Array) => {
    const size = Buffer.alloc(content.length < 126 ? 2 : 4);
    size[0] = 0x80 | kind;
    size[1] = 0x80 | (content.length < 126 ? content.length : 126);
    if (content.length >= 126) size.writeUInt16BE(content.length, 2);
    const mask = randomBytes(4);
    stream?.write(Buffer.concat([size, mask, content.map((byte, index) => byte ^ mask[index % 4]!)]));
  };
  const socket: RelaySocket = {
    binaryType: 'arraybuffer',
    onopen: null,
    onmessage: null,
    onclose: null,
    send: (data) => (typeof data === 'string' ? write(TEXT!, Buffer.from(data)) : write(BINARY!, data)),
    // The event follows, as in a real one.
    close: () => void setTimeout(end, 0, 1000),
  };

  let held = Buffer.alloc(0);
  /** Takes the next whole frame. The relay sends every message in one. */
  const next = (): [kind: number, content: Buffer] | undefined => {
    if (held.length < 2) return undefined;
    const [short, extra] = [held[1]!, held[1] === 126 ? 2 : held[1] === 127 ? 8 : 0];
    if (held.length < 2 + extra) return undefined;
    const length = extra === 0 ? short : extra === 2 ? held.readUInt16BE(2) : Number(held.readBigUInt64BE(2));
    if (held.length < 2 + extra + length) return undefined;
    const frame: [number, Buffer] = [held[0]! & 15, held.subarray(2 + extra, 2 + extra + length)];
    held = held.subarray(2 + extra + length);
    return frame;
  };
  const read = (data: Buffer) => {
    held = Buffer.concat([held, data]);
    for (let frame = next(); frame && !over; frame = next()) {
      const [kind, content] = frame;
      if (kind === TEXT) socket.onmessage?.({ data: content.toString() });
      else if (kind === BINARY) socket.onmessage?.({ data: Uint8Array.from(content).buffer });
      else if (kind === PING) write(PONG!, content);
      else if (kind === CLOSE) end(content.length >= 2 ? content.readUInt16BE(0) : 1005);
    }
  };

  const headers = {
    Connection: 'Upgrade',
    Upgrade: 'websocket',
    'Sec-WebSocket-Version': '13',
    'Sec-WebSocket-Key': randomBytes(16).toString('base64'),
  };
  const asking = request(url.replace(/^ws:/, 'http:'), { headers, agent: false });
  asking.on('upgrade', (_, upgraded, first) => {
    stream = upgraded as Socket;
    stream.on('data', read).on('close', () => end(1006)).on('error', () => end(1006));
    socket.onopen?.();
    read(first);
  });
  asking.on('response', () => end(1006)).on('error', () => end(1006));
  asking.end();
  return socket;
}
