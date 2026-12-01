// Listens for Tuya device broadcasts on the LAN and prints each device found.
// No dependencies. Usage: node tools/discover.js [seconds]
const dgram = require('dgram');
const crypto = require('crypto');

const UDP_KEY = crypto.createHash('md5').update('yGAdlopoPVldABfn').digest();
const seconds = Number(process.argv[2] || 20);
const found = new Map();

function parse(msg) {
  const prefix = msg.readUInt32BE(0);
  if (prefix === 0x000055aa) {
    const len = msg.readUInt32BE(12);
    const body = msg.subarray(20, 16 + len - 8);
    try {
      const d = crypto.createDecipheriv('aes-128-ecb', UDP_KEY, null);
      return Buffer.concat([d.update(body), d.final()]).toString('utf8');
    } catch {
      return body.toString('utf8'); // v3.1 broadcasts are plain JSON
    }
  }
  if (prefix === 0x00006699) {
    const len = msg.readUInt32BE(14);
    const iv = msg.subarray(18, 30);
    const ct = msg.subarray(30, 18 + len - 16);
    const tag = msg.subarray(18 + len - 16, 18 + len);
    const d = crypto.createDecipheriv('aes-128-gcm', UDP_KEY, iv);
    d.setAAD(msg.subarray(4, 18));
    d.setAuthTag(tag);
    return Buffer.concat([d.update(ct), d.final()]).toString('utf8');
  }
  throw new Error('unknown prefix ' + prefix.toString(16));
}

for (const port of [6666, 6667, 7000]) {
  const sock = dgram.createSocket({ type: 'udp4', reuseAddr: true });
  sock.on('error', (e) => console.error(`port ${port}: ${e.message}`));
  sock.on('message', (msg, rinfo) => {
    try {
      const text = parse(msg);
      const json = JSON.parse(text.slice(text.indexOf('{'), text.lastIndexOf('}') + 1));
      if (!json.gwId || found.has(json.gwId)) return;
      found.set(json.gwId, json);
      console.log(`[port ${port}] ${rinfo.address}`, JSON.stringify(json));
    } catch (e) {
      console.error(`[port ${port}] ${rinfo.address} undecodable: ${e.message}`);
    }
  });
  sock.bind(port);
}

console.log(`Listening for ${seconds}s...`);
setTimeout(() => {
  console.log(`Done. ${found.size} device(s) found.`);
  process.exit(0);
}, seconds * 1000);
