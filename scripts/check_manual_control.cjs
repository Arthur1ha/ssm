/* Simulated delayed HTTP only; current native-control UI is checked by
 * check_continuous_velocity.cjs and check_behavior_frontend.cjs --control. */
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const root = path.resolve(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');

async function checkTransport() {
  const pending = [];
  const ui = vm.createContext({crypto:{randomUUID}});
  vm.runInContext(read('app/src/CommandBus.js')+'\nthis.bus=commandBus;',ui);
  ui.bus.command = (_unit,_action,params,options) => new Promise(resolve=>pending.push({params,options,resolve}));
  const move = vx=>ui.bus.velocity('go2','velocity',{vx,vy:0,vyaw:0},()=>{});
  move(.1); move(.2); move(.3); move(.4);
  assert.equal(pending.length,1,'Only the opening frame may be in flight before controller admission');
  move(0);
  assert.equal(pending.length,2,'Release was blocked behind in-flight movement');
  assert.equal(pending[1].params.sequence,5);
  assert.equal(pending[1].options.keepalive,true,'Release should survive a page navigation');
  assert.equal(pending[0].options.timeoutMs,10000,'Opening must allow old cleanup and fresh stop proof');
  assert.equal(pending[0].params.controller_id,pending[1].params.controller_id);
  pending[0].resolve({result:'accepted'});
  pending[1].resolve({result:'accepted'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(pending.length,2,'Queued movement was replayed after release');
  move(.2);
  assert.equal(pending[2].params.sequence,1,'A new gesture must start its own ordering sequence');
  assert.notEqual(pending[2].params.controller_id,pending[1].params.controller_id,
    'A new gesture must not inherit an old goal identity');
  pending[2].resolve({result:'accepted'});
  await new Promise(resolve=>setImmediate(resolve));
  // Pending samples are coalesced to the newest complete pair of stick values.
  move(.1); move(.2); move(.3); move(.4);
  const start=pending.length;
  pending[start-2].resolve({result:'accepted'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(pending.length,start+1);
  assert.equal(pending.at(-1).params.vx,.4);
  pending[start-1].resolve({result:'accepted'});
  pending.at(-1).resolve({result:'accepted'});
  await new Promise(resolve=>setImmediate(resolve));
  // A rapid restart can overlap the previous gesture's release. Its opening
  // frame must survive coalescing, or the server cannot bind its new goal.
  move(.1); move(.2); move(0);
  const oldFrames=pending.slice(-3);
  move(.3); move(.4);
  const beforeRestart=pending.length;
  oldFrames[0].resolve({result:'accepted'});
  await new Promise(resolve=>setImmediate(resolve));
  oldFrames[1].resolve({result:'accepted'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(pending[beforeRestart].params.sequence,1);
  assert.equal(pending[beforeRestart].params.vx,.3);
  assert.notEqual(pending[beforeRestart].params.controller_id,oldFrames[0].params.controller_id);
  oldFrames[2].resolve({result:'accepted'});
  pending[beforeRestart].resolve({result:'accepted'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(pending.at(-1).params.sequence,2);
  assert.equal(pending.at(-1).params.vx,.4);
  pending.at(-1).resolve({result:'accepted'});
  await new Promise(resolve=>setImmediate(resolve));
}

(async()=>{
  await checkTransport();
  console.log('PASS: bounded velocity transport, immediate release, controller identity, and sequence ordering.');
})().catch(error=>{console.error(error); process.exitCode=1;});
