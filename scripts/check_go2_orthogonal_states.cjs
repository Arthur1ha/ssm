/* Parallel base-state projection and layout regression. No API or device calls.
 * Run: node scripts/check_go2_orthogonal_states.cjs */
const fs=require('node:fs'),assert=require('node:assert/strict');
const B=require('../app/src/utils/behaviorDraft.js');
const clone=value=>JSON.parse(JSON.stringify(value));
const body={id:'body',label:'身体',state_field:'body_state',states:['standing','lying','sitting','moving'],transitions:[
  ['standing','lying','StandDown'],['lying','standing','StandUp'],['standing','sitting','Sit'],
  ['sitting','standing','RiseSit'],['standing','moving','Move'],['moving','standing','StopMove'],
  ['standing','standing','Hello']].map(([src,dst,action])=>({id:action,src,dst,action,trigger:action,label:action}))};
const life={id:'life',label:'行为',state_field:'life_state',states:['idle','play','explore','rest'],transitions:[
  ...[['idle','explore','start_explore'],['explore','idle','stop_explore'],['idle','idle','stop_explore'],
    ['idle','rest','request_rest'],['play','rest','request_rest'],['explore','rest','request_rest'],['rest','idle','wake']]
    .map(([src,dst,action])=>({id:src+':'+action,src,dst,action:'LIFE',trigger:action,label:action,params:{action},training_fixed_params:['action']})),
  {id:'task',src:'idle',dst:'play',trigger:'task_accepted',label:'接到任务'},
  {id:'exploration_task',src:'explore',dst:'play',trigger:'task_accepted',label:'接到任务'},
  {id:'finished',src:'play',dst:'idle',trigger:'task_finished',label:'任务结束'},
  {id:'resume',src:'play',dst:'explore',trigger:'task_finished',label:'恢复探索'}]};
const card={state_machine:{primary_region:'body',regions:[life,body]},skills:[]};
const single=B.baseGraph({state_machine:{primary_region:'body',regions:[body]}});
const combined=B.baseGraph(card);
assert.equal(combined.nodes.length,8);
assert.deepEqual(combined.nodes.filter(node=>node.region==='body'),single.nodes,
  'Adding behavior leaves the original physical node identities, positions and order intact');
assert.deepEqual(combined.edges.filter(edge=>edge.controlSpec.region==='body'),single.edges,
  'Adding behavior preserves original physical controls and their grouping');
assert.equal(combined.nodes.filter(node=>node.value==='play').length,1,'Automatic task states appear without a synthetic manual command');
assert(combined.links.some(link=>link.observationTransition.trigger==='task_accepted'));
for(const edge of [...combined.edges,...combined.links]){
  const source=combined.nodes.find(node=>node.id===edge.source),target=combined.nodes.find(node=>node.id===edge.target);
  assert.equal(source.region,target.region,'A base conversion remains within its declared region');
}
const engine=new Function('ELK',fs.readFileSync('app/src/utils/behaviorLayout.js','utf8')+
  ';return {auto:behaviorBoardAutoLayout,scene:behaviorBoardSceneLayout};')(require('../app/vendor/elk.bundled.js'));
(async()=>{
  const sizes=Object.fromEntries(combined.edges.map(edge=>[edge.id,{width:180,height:42}]));
  const baseline=await engine.auto(single,sizes,120,56);
  const result=await engine.auto(combined,sizes,120,56);
  assert.deepEqual(result.graph.nodes.filter(node=>node.region==='body'),baseline.graph.nodes,
    'The original physical arrangement stays identical when a parallel region is added');
  const before=engine.scene(baseline.graph,sizes,baseline.cache,120,56);
  const after=engine.scene(result.graph,sizes,result.cache,120,56);
  assert.deepEqual(clone(after.geometries.filter(edge=>single.edges.some(original=>original.id===edge.id))),clone(before.geometries),
    'The original physical connection routes stay identical');
  assert.deepEqual(after.regions.map(region=>region.id),['body','life']);
  assert(!after.needsArrangement);
  const lifeNodes=result.graph.nodes.filter(node=>node.region==='life'),lifeNodeIds=new Set(lifeNodes.map(node=>node.id));
  const lifeGraph={...result.graph,regions:undefined,nodes:lifeNodes,
    edges:result.graph.edges.filter(edge=>lifeNodeIds.has(edge.source)),links:result.graph.links.filter(edge=>lifeNodeIds.has(edge.source))};
  const lifeScene=engine.scene(lifeGraph,sizes,result.cache.regionCaches.get('life'),120,56);
  const position=value=>lifeNodes.find(node=>node.value===value),center=position('play');
  assert.equal(position('idle').y,center.y);assert.equal(position('explore').y,center.y);
  assert(position('idle').x<center.x && position('explore').x>center.x);
  assert.equal(position('rest').x,center.x);assert(position('rest').y>center.y);
  assert.equal(lifeGraph.edges.length+lifeGraph.links.length,11,'Default regression includes the complete behavior topology');
  assert(lifeScene.bounds.height<=700 && !lifeScene.needsArrangement,
    'Default geometry keeps all seven controls and four feedback links compact around interaction');
  const firstBody=clone(result.graph.nodes.filter(node=>node.region==='body'));
  const changed={...result.graph,edges:result.graph.edges.map(edge=>edge.controlSpec.region==='life'
    ?{...edge,position:undefined}:edge)};
  const resized={...sizes,...Object.fromEntries(changed.edges.filter(edge=>edge.controlSpec.region==='life')
    .map(edge=>[edge.id,{width:340,height:90}]))};
  const refreshed=await engine.auto(changed,resized,120,56,{cache:result.cache,preservePositions:true});
  assert.deepEqual(refreshed.graph.nodes.filter(node=>node.region==='body'),firstBody,
    'Behavior-card resizing cannot displace physical states');
  const fixturePath=process.env.SSM_CHECK_FIXTURE || process.env.SSM_CHECK_BEHAVIOR_FIXTURE;
  if(fixturePath){
    const fixtures=JSON.parse(fs.readFileSync(fixturePath,'utf8')),actual=fixtures.go2 || fixtures.dog;
    assert(actual?.card && actual?.catalog,'The actual-Card regression requires current Go2 declarations');
    const input=B.baseGraph(actual.card,actual.catalog),actualRegions=input.regions;
    const measured=process.env.SSM_LAYOUT_METRICS?JSON.parse(fs.readFileSync(process.env.SSM_LAYOUT_METRICS,'utf8')).measured:null;
    const labelSizes=measured || Object.fromEntries(input.edges.map(edge=>[edge.id,{width:180,height:42}]));
    const arranged=await engine.auto(input,labelSizes,120,56);
    const regionGraph=(graph,id)=>{const field=actualRegions.find(region=>region.id===id).state_field;
      const nodes=graph.nodes.filter(node=>node.field===field),ids=new Set(nodes.map(node=>node.id));
      return {...graph,regions:undefined,nodes,edges:graph.edges.filter(edge=>ids.has(edge.source)),links:graph.links.filter(edge=>ids.has(edge.source))};};
    const bodyInput=regionGraph(input,'body'),bodyOnly=await engine.auto(bodyInput,labelSizes,120,56);
    const full=engine.scene(arranged.graph,labelSizes,arranged.cache,120,56);
    assert.deepEqual(arranged.graph.nodes.filter(node=>node.region==='body'),bodyOnly.graph.nodes,
      'The actual Card preserves the original body centers exactly');
    const bodyIds=new Set(bodyOnly.graph.edges.concat(bodyOnly.graph.links).map(edge=>edge.id));
    assert.deepEqual(clone(full.geometries.filter(edge=>bodyIds.has(edge.id))),
      clone(engine.scene(bodyOnly.graph,labelSizes,bodyOnly.cache,120,56).geometries),
      'The actual Card preserves all original body routes exactly');
    const behavior=regionGraph(arranged.graph,'life'),scene=engine.scene(behavior,labelSizes,arranged.cache.regionCaches.get('life'),120,56);
    const byState=value=>behavior.nodes.find(node=>node.value===value),hub=byState('play');
    assert.equal(byState('idle').y,hub.y);assert.equal(byState('explore').y,hub.y);
    assert(byState('idle').x<hub.x && byState('explore').x>hub.x);
    assert.equal(byState('rest').x,hub.x);assert(byState('rest').y>hub.y);
    assert.equal(behavior.edges.length+behavior.links.length,11,'The full Card retains all seven controls and four observation links');
    for(const key of ['edges','links'])assert.deepEqual(behavior[key].map(edge=>[edge.id,edge.source,edge.target]),
      regionGraph(input,'life')[key].map(edge=>[edge.id,edge.source,edge.target]),'Compactness never removes or rewires a real relation');
    assert(!scene.needsArrangement && !scene.hasBlockedRoutes && !scene.hasDetachedLabels);
    assert(scene.bounds.height<=700,'All measured controls and complete true routes fit in a compact behavior region');
    console.log('PASS: full actual Card, centered interaction, eleven real behavior relations and unchanged body geometry; behavior bounds '+JSON.stringify(scene.bounds));
    if(process.env.SSM_LAYOUT_BASELINE_SOURCE){
      const beforeEngine=new Function('ELK',fs.readFileSync(process.env.SSM_LAYOUT_BASELINE_SOURCE,'utf8')+
        ';return {auto:behaviorBoardAutoLayout,scene:behaviorBoardSceneLayout};')(require('../app/vendor/elk.bundled.js'));
      const old=await beforeEngine.auto(input,labelSizes,120,56),oldLife=regionGraph(old.graph,'life');
      const before=beforeEngine.scene(oldLife,labelSizes,old.cache.regionCaches.get('life'),120,56);
      assert(scene.bounds.height<before.bounds.height*.75,'Pair-local routes substantially reduce the former stacked-perimeter height');
      console.log('MEASURED behavior bounds before '+JSON.stringify(before.bounds)+' after '+JSON.stringify(scene.bounds));
    }
    if(fixtures.lamp){
      const lamp=B.baseGraph(fixtures.lamp.card,fixtures.lamp.catalog),placed=await engine.auto(lamp,{},120,56);
      const lampScene=engine.scene(placed.graph,{},placed.cache,120,56);
      assert.equal(placed.graph.nodes.length,3);
      assert.deepEqual(placed.graph.edges.map(edge=>[edge.id,edge.source,edge.target]),lamp.edges.map(edge=>[edge.id,edge.source,edge.target]));
      assert(!lampScene.needsArrangement && !lampScene.hasBlockedRoutes && !lampScene.hasDetachedLabels,
        'The existing lamp triangle retains every relation without overlaps or blocked routes');
    }
  }
  console.log('PASS: eight base states, independent behavior controls and task feedback, unchanged physical nodes and routes across parallel-region layout.');
})().catch(error=>{console.error(error);process.exitCode=1;});
