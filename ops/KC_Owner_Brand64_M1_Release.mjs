import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
import {pathToFileURL} from 'node:url';

const app='tianjinpipixia/knit-compass-v04-current';
const data='tianjinpipixia/knit-compass-photo-capture';
const ownerHead='4b923836f5c685c95dd779fc69eb4e8e82462a2b';
const runnerHead='18755c917090685cf03beb334a4ed4d2361c6847';
const runId='m1-20261201T090105-39055716';
const initialFeed='d2afe447cbd1bd2896b413f6057f963a10f9c3c5';
const expectedManifest='ea6bf4101cbc118da4f411fe5db1624a3d3f9570579b5c94c5a7811b08d691a7';
const worker='knit-compass-next-staging';
const account='7cfac35179f5993c7a93ce5690258a99';
const origin='https://'+worker+'.knitcompass.workers.dev';
const pr=989;
const BR='refs/heads/brand64/flash-feed';
const root='data/brand-md-monitoring/direct-scans/';
const route='/owner/md/product-research';
const passedCandidate={
  directory:'kc-989-owner-srNdl6',
  tree:'767997190ceda98077a84a0c9680e67d50d23f6f',
  bundle:'412bf52a1502ce9ec90693d6e914c524da6489137eff14bdad7b5945b71d04c8',
};
const allowedFiles=new Map([
  ['worker/next-kc/owner-md-source-bridge.mjs','94f0cd49779e38573b2131efe1cbd923c9c65ed3'],
  ['scripts/kc-v1-md-source-preflight.mjs','25aebe3e0a5685d0815289d2f3ba344e4f72530a'],
]);
const uuid=/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
const commit=/^[a-f0-9]{40}$/;
const sha=b=>createHash('sha256').update(b).digest('hex');
const edgeMarker='\nKC_BRAND64_EDGE_HTTP\n';
const normal=x=>Array.isArray(x)?x.map(normal):x&&typeof x==='object'?
  Object.fromEntries(Object.keys(x).sort().map(k=>[k,normal(x[k])])):x;
const same=(a,b,code)=>assert.ok(JSON.stringify(normal(a))===JSON.stringify(normal(b)),code);
function bindings(rows){
  assert.ok(Array.isArray(rows)&&rows.length>0&&new Set(rows.map(x=>x.name)).size===rows.length,'BINDINGS_INVALID');
  assert.ok(rows.filter(x=>x.type==='d1').length===3&&rows.filter(x=>x.type==='r2_bucket').length===1,'STORAGE_BINDINGS_CHANGED');
  return rows.map(({name,type,id,database_id,bucket_name,text})=>{
    assert.ok(typeof name==='string'&&name.length,'BINDING_NAME_INVALID');
    if(type==='d1'){assert.ok(uuid.test(id??database_id),'D1_BINDING_INVALID');return {name,type,id:id??database_id};}
    if(type==='r2_bucket'){assert.ok(typeof bucket_name==='string'&&bucket_name.length,'R2_BINDING_INVALID');return {name,type,bucket_name};}
    assert.ok(type==='plain_text'&&typeof text==='string','UNREVIEWED_BINDING_TYPE');
    return {name,type,text};
  }).sort((a,b)=>a.name.localeCompare(b.name));
}
function traffic(d){
  assert.ok(uuid.test(d?.id)&&Array.isArray(d.versions)&&d.versions.length>0&&
    new Set(d.versions.map(v=>v?.version_id)).size===d.versions.length&&
    d.versions.every(v=>uuid.test(v?.version_id)&&(v.percentage===0||v.percentage===100))&&
    d.versions.filter(v=>v.percentage===100).length===1,'TRAFFIC_NOT_CONFIRMED');
  return d.versions.map(({version_id,percentage})=>({version_id,percentage}))
    .sort((a,b)=>a.version_id.localeCompare(b.version_id));
}
function verifyTraffic(d,id){
  const live=traffic(d).find(v=>v.percentage===100).version_id;
  if(id!==undefined)assert.equal(live,id,'TRAFFIC_NOT_CONFIRMED');
  return live;
}
function parseEdge(raw){
  const mark=raw.lastIndexOf(edgeMarker);
  assert.ok(mark>=0,'EDGE_RESPONSE_FRAMING_FAILED');
  const [s,type,location]=raw.slice(mark+edgeMarker.length).split('\n');
  assert.match(s,/^[1-5][0-9]{2}$/,'EDGE_STATUS_UNAVAILABLE');
  return {status:Number(s),type,location,body:raw.slice(0,mark)};
}
function ownerGate(r){
  let target;
  try{target=new URL(r.location||'/',origin);}catch{throw Error('OWNER_REDIRECT_URL_INVALID');}
  assert.ok(r.status===302&&target.protocol==='https:'&&
    (target.hostname===new URL(origin).hostname||target.hostname.endsWith('.cloudflareaccess.com'))&&
    target.pathname.startsWith('/cdn-cgi/access/login'),'OWNER_ACCESS_BOUNDARY_CHANGED');
}
function healthGate(r){
  if(r.status===302){
    ownerGate(r);
    return 'ACCESS_PROTECTED';
  }
  assert.ok(r.status===200,'WORKER_HEALTH_HTTP_'+r.status);
  assert.ok(/^application\/json(?:;|$)/i.test(r.type??''),'WORKER_HEALTH_NOT_JSON');
  let json;
  try{json=JSON.parse(r.body);}catch{throw Error('WORKER_HEALTH_INVALID_JSON');}
  assert.ok(json.product==='Knit Compass'&&json.version==='1.0.0'&&json.stage==='release','WRONG_WORKER');
  return 'PUBLIC_RELEASE_HEALTH';
}
if(process.argv[2]==='--self-test'){
  const id='f7e327d7-0409-443f-bcdf-929c2b4c4ff1';
  const zero='0b36a564-297a-4904-8730-3a5e45f7a766';
  const rows=['A','B','C'].map(name=>({name,type:'d1',database_id:'f7e327d7-0409-443f-bcdf-929c2b4c4ff1'}))
    .concat([{name:'R',type:'r2_bucket',bucket_name:'mock'},{name:'F',type:'plain_text',text:'true'}]);
  assert.equal(bindings(rows).length,5);
  assert.throws(()=>bindings([...rows,{name:'K',type:'secret_text'}]),/UNREVIEWED/);
  const liveEntry={version_id:id,percentage:100}, zeroEntry={version_id:zero,percentage:0};
  verifyTraffic({id,versions:[liveEntry]},id);
  assert.equal(verifyTraffic({id,versions:[zeroEntry,liveEntry]}),id);
  assert.equal(verifyTraffic({id,versions:[liveEntry,zeroEntry]},id),id);
  same(traffic({id,versions:[zeroEntry,liveEntry]}),traffic({id,versions:[liveEntry,zeroEntry]}),'TRAFFIC_ORDER');
  assert.throws(()=>verifyTraffic({id,versions:[zeroEntry,liveEntry]},zero),/TRAFFIC/);
  assert.throws(()=>verifyTraffic({id,versions:[{version_id:id,percentage:0}]},id),/TRAFFIC/);
  assert.throws(()=>verifyTraffic({id,versions:[liveEntry,{...zeroEntry,percentage:100}]}),/TRAFFIC/);
  assert.throws(()=>verifyTraffic({id,versions:[{...liveEntry,percentage:95},{...zeroEntry,percentage:5}]}),/TRAFFIC/);
  const parsed=(body,s,type='',location='')=>parseEdge(body+edgeMarker+s+'\n'+type+'\n'+location);
  ownerGate(parsed('',302,'text/html','https://knitcompass.cloudflareaccess.com/cdn-cgi/access/login/example'));
  assert.throws(()=>ownerGate(parsed('',200,'text/html')),/OWNER_ACCESS/);
  assert.throws(()=>ownerGate(parsed('',302,'text/html','https://other.test/login')),/OWNER_ACCESS/);
  assert.equal(healthGate(parsed('{"product":"Knit Compass","version":"1.0.0","stage":"release"}',200,'application/json')),'PUBLIC_RELEASE_HEALTH');
  assert.equal(healthGate(parsed('Sign in',302,'text/html',
    'https://knitcompass.cloudflareaccess.com/cdn-cgi/access/login/example')),'ACCESS_PROTECTED');
  assert.throws(()=>healthGate(parsed('Sign in',302,'text/html','https://other.test/login')),/OWNER_ACCESS/);
  assert.throws(()=>healthGate(parsed('Sign in',200,'text/html')),/WORKER_HEALTH_NOT_JSON/);
  console.log('KC_BRAND64_RELEASE_SELF_TEST_PASS');
  process.exit(0);
}

assert.equal(process.argv[2],'--deploy-and-resume','Specify --deploy-and-resume for the approved Owner release');
assert.equal(process.platform,'darwin','M1 Pro macOS is required');
process.umask(0o077);
const tail=process.argv.slice(3);
const resume=tail.length===2&&tail[0]==='--resume-release'?tail[1]:null;
assert.ok(tail.length===0||(resume!==null&&/^kc-989-owner-[A-Za-z0-9]{6}$/.test(resume)),
  'RELEASE_RESUME_DIRECTORY_INVALID');
const dir=resume?path.join(os.tmpdir(),resume):fs.mkdtempSync(path.join(os.tmpdir(),'kc-989-owner-'));
if(resume){
  assert.ok(fs.lstatSync(dir).isDirectory()&&!fs.lstatSync(dir).isSymbolicLink(),'RELEASE_RESUME_DIRECTORY_INVALID');
  assert.ok(['upload-intent.json','deploy-intent.json'].every(x=>!fs.existsSync(path.join(dir,x))),
    'PRIOR_MUTATION_REQUIRES_LIVE_STATUS_CHECK');
}
const source=path.join(dir,'source');
const runtimePath=path.join(os.homedir(),'Developer/KnitCompassBrand64Runtime');
const runPath=path.join(runtimePath,'runs',runId);
const log=path.join(dir,'release.log');
let phase='PREPARE_RUN';
console.log('KC_BRAND64_RELEASE_DIRECTORY '+dir);
const ghPath=fs.existsSync(path.join(os.homedir(),'.local/bin/gh'))?
  path.join(os.homedir(),'.local/bin/gh'):'gh';
const env={...process.env,GH_PROMPT_DISABLED:'1',WRANGLER_SEND_METRICS:'false',
  WRANGLER_WRITE_LOGS:'false',WRANGLER_LOG_SANITIZE:'true',
  WORKERS_CI:'0',GITHUB_ACTIONS:'false',GIT_TERMINAL_PROMPT:'0'};
function cmd(exe,args,{cwd=dir,tag='COMMAND_FAILED',ms=120000,visible=false,extra={}}={}){
  const childEnv={...env,...extra};
  try{
    return execFileSync(exe,args,{cwd,env:childEnv,encoding:'utf8',timeout:ms,maxBuffer:28_000_000,
      stdio:visible?'inherit':['ignore','pipe','pipe']})??'';
  }catch(e){
    if(!/AUTH_TOKEN|ACCESS/.test(tag)){
      fs.appendFileSync(log,tag+' '+String(e?.stderr??'').split('\n').slice(-12).join('\n')+'\n');
    }
    throw Error(tag);
  }
}
const shellQuote=s=>"'"+s.replaceAll("'","'\\''")+"'";
const apiGh=(suffix,args=[])=>JSON.parse(cmd(ghPath,['api',...args,suffix],{tag:'GITHUB_API_FAILED'}));
const ref=repo=>apiGh('repos/'+repo+'/git/ref/heads/main').object.sha;
const readPr=()=>{
  const p=apiGh('repos/'+app+'/pulls/'+pr);
  assert.ok(p.head.sha===ownerHead&&p.base.ref==='main'&&p.base.repo.full_name===app,'PR_CHANGED');
  return p;
};
const git=(args,tag)=>cmd('/usr/bin/git',args,{cwd:source,tag:tag??'GIT_FAILED',
  extra:{GIT_CONFIG_COUNT:'2',GIT_CONFIG_KEY_0:'credential.helper',GIT_CONFIG_VALUE_0:'',
    GIT_CONFIG_KEY_1:'credential.https://github.com.helper',
    GIT_CONFIG_VALUE_1:'!'+shellQuote(ghPath)+' auth git-credential'}}).trimEnd();
const record=(name,x)=>fs.writeFileSync(path.join(dir,name+'.json'),JSON.stringify(x,null,2)+'\n',{mode:0o600});
const raw=(repo,file,rev)=>cmd(ghPath,['api','-H','Accept: application/vnd.github.raw+json',
  'repos/'+repo+'/contents/'+file+'?ref='+rev],{tag:'GITHUB_RAW_FETCH_FAILED'});
function getReceipt(){
  return JSON.parse(fs.readFileSync(path.join(runPath,'receipt.json'),'utf8'));
}
function prepareRunner(){
  const payload=raw(data,'ops/brand64_macos.py',runnerHead);
  const blob=apiGh('repos/'+data+'/contents/ops/brand64_macos.py?ref='+runnerHead);
  const contents=Buffer.from(payload);
  const computed=createHash('sha1').update('blob '+contents.length+'\0').update(contents).digest('hex');
  assert.equal(computed,blob.sha,'RUNNER_BYTES_CHANGED');
  const temp=path.join(dir,'brand64_macos.py');
  fs.writeFileSync(temp,contents,{mode:0o700});
  const current=getReceipt();
  if(!['PREPARED_READBACK_PASS_NO_PRODUCTION_WRITE','REMOTE_FEED_READBACK_PASS'].includes(current.status)){
    cmd('/usr/bin/python3',['-B',temp,'--prepare-resume',runId],
      {tag:'STAGED_COLLECTION_CONTINUATION_FAILED',visible:true,ms:180000});
  }
  const prep=getReceipt();
  assert.ok(['PREPARED_READBACK_PASS_NO_PRODUCTION_WRITE','REMOTE_FEED_READBACK_PASS'].includes(prep.status)&&
    prep.manifest_sha256===expectedManifest&&prep.product_count===4891&&prep.observed_products===1700&&
    prep.observed_brands===38&&prep.base_commit===initialFeed&&commit.test(prep.staged_commit??''),
    'SAVED_COLLECTION_EVIDENCE_MISMATCH');
  const liveFeed=apiGh('repos/'+data+'/git/ref/heads/brand64/flash-feed').object.sha;
  assert.ok(liveFeed===initialFeed||liveFeed===prep.staged_commit,'FEED_CHANGED_CONCURRENTLY');
  return {temp,prep};
}
async function fixture(artifacts){
  const {prep}=artifacts;
  const staging=path.join(runPath,'staging.git');
  if(!fs.existsSync(staging)){
    assert.equal(prep.status,'REMOTE_FEED_READBACK_PASS','M1_STAGE_MISSING');
    return;
  }
  const {readPinnedCurrentBrand64Md,readChecksumBoundBrand64Md}=await import(pathToFileURL(
    path.join(source,'worker/next-kc/owner-md-source-bridge.mjs')));
  const fetchImpl=async url=>{
    const u=new URL(url);
    const match=u.pathname.match(new RegExp('^/'+data+'/(refs/heads/brand64/flash-feed|[a-f0-9]{40})/'+root+'(.+)$'));
    assert.ok(u.hostname==='raw.githubusercontent.com'&&match&&/^[a-zA-Z0-9/_.-]+$/.test(match[2])&&
      !match[2].includes('..'),'FIXTURE_REQUEST_UNEXPECTED');
    const revision=match[1].startsWith('refs/')?prep.staged_commit:match[1];
    return new Response(cmd('/usr/bin/git',['--git-dir='+staging,'show',revision+':'+root+match[2]],
      {tag:'STAGED_DATA_READ_FAILED'}));
  };
  const daily=await readChecksumBoundBrand64Md({fetchImpl,brandId:'BR-00004'});
  const search=await readPinnedCurrentBrand64Md({fetchImpl,brandId:'BR-00004',includeCumulative:true});
  assert.ok(daily.observed_on==='2026-12-01'&&daily.collection_run_id===runId&&daily.brand_details.total===52&&
    daily.manifest_sha256===expectedManifest&&daily.collection_run_independently_verified===false&&
    search.observed_on===daily.observed_on&&search.manifest_sha256===daily.manifest_sha256&&
    search.canonical_unique_product_count===4891&&search.immutable_current_source,
    'OWNER_STAGED_DATA_READ_FAILED');
  console.log('KC_BRAND64_STAGED_PRODUCT_RESEARCH_PASS');
}
function stage(p,main){
  if(resume){
    assert.equal(git(['rev-parse','HEAD']),main,'RESUME_MAIN_MOVED');
    assert.equal(git(['diff','--name-only']),'','RESUME_WORKTREE_CHANGED');
    if(!p.merged){
      for(const [file,base] of allowedFiles){
        assert.equal(git(['rev-parse',main+':'+file]),base,'OVERLAPPING_MAIN_CHANGE');
        assert.equal(git(['hash-object',file]),git(['rev-parse',ownerHead+':'+file]),'RESUME_FILE_CHANGED');
        assert.equal(git(['rev-parse',':'+file]),git(['rev-parse',ownerHead+':'+file]),'RESUME_INDEX_CHANGED');
      }
      same(git(['diff','--cached','--name-only']).split('\n').sort(),[...allowedFiles.keys()].sort(),'RELEASE_SCOPE_CHANGED');
    }else assert.equal(git(['diff','--cached','--name-only']),'','RESUME_INDEX_CHANGED');
    return git(['write-tree']);
  }
  fs.mkdirSync(source);
  git(['init','-q']);
  git(['fetch','--depth=1','--no-tags','https://github.com/'+app+'.git','refs/heads/main']);
  assert.equal(git(['rev-parse','FETCH_HEAD']),main,'MAIN_MOVED');
  git(['checkout','-q','--detach',main]);
  if(!p.merged){
    git(['fetch','--depth=1','--no-tags','https://github.com/'+app+'.git','refs/pull/'+pr+'/head']);
    assert.equal(git(['rev-parse','FETCH_HEAD']),ownerHead,'PR_FETCH_CHANGED');
    for(const [file,expectedBase] of allowedFiles){
      assert.equal(git(['rev-parse',main+':'+file]),expectedBase,'OVERLAPPING_MAIN_CHANGE');
      fs.writeFileSync(path.join(source,file),cmd('/usr/bin/git',['show',ownerHead+':'+file],
        {cwd:source,tag:'PR_FILE_UNAVAILABLE'}));
      const digest=git(['hash-object',file]);
      assert.equal(digest,git(['rev-parse',ownerHead+':'+file]),'STAGED_FILE_MISMATCH');
    }
    git(['add','--',...allowedFiles.keys()]);
    same(git(['diff','--cached','--name-only']).split('\n').sort(),[...allowedFiles.keys()].sort(),'RELEASE_SCOPE_CHANGED');
  }else assert.equal(main,p.merge_commit_sha,'MERGED_PR_IS_NOT_CURRENT_MAIN');
  return git(['write-tree']);
}
function deps(){
  const pkg=JSON.parse(fs.readFileSync(path.join(source,'package.json'),'utf8'));
  assert.equal(pkg.packageManager,'pnpm@11.19.0','PACKAGE_MANAGER_CHANGED');
  const program=path.join(source,'node_modules/.bin/wrangler');
  if(!resume||!fs.existsSync(program))
    cmd('npm',['exec','--yes','--package='+pkg.packageManager,'--','pnpm','install','--frozen-lockfile'],
      {cwd:source,tag:'LOCKED_DEPENDENCIES_INSTALL_FAILED',visible:true,ms:360000});
  return program;
}
function token(wrangler){
  if(process.env.CLOUDFLARE_API_TOKEN!==undefined){
    assert.match(process.env.CLOUDFLARE_API_TOKEN,/^\S+$/,'EXPLICIT_AUTH_TOKEN_INVALID');
    return process.env.CLOUDFLARE_API_TOKEN;
  }
  function wranglerToken(){
    const auth=JSON.parse(cmd(wrangler,['auth','token','--json'],{cwd:source,tag:'CLOUDFLARE_AUTH_TOKEN_UNAVAILABLE'}));
    assert.ok(['oauth','api_token'].includes(auth.type)&&/^\S+$/.test(auth.token??''),'CLOUDFLARE_AUTH_TOKEN_INVALID');
    return auth.token;
  }
  try{return wranglerToken();}catch{
    assert.ok(process.stdin.isTTY,'CLOUDFLARE_LOGIN_REQUIRED');
    console.log('KC_BRAND64_CLOUDFLARE_LOGIN_REQUIRED');
    cmd(wrangler,['login'],{cwd:source,tag:'CLOUDFLARE_LOGIN_FAILED',visible:true,ms:170000});
    return wranglerToken();
  }
}
function releaseCloud(wrangler){
  let auth=token(wrangler);
  return async function api(suffix,body){
    const post=body!==undefined;
    assert.ok(!post||['/versions?bindings_inherit=strict','/deployments'].includes(suffix),'UNSCOPED_MUTATION');
    const endpoint=suffix.startsWith('/@/')?'/workers/workers/'+worker+suffix.slice(2):'/workers/scripts/'+worker+suffix;
    const url='https://api.cloudflare.com/client/v4/accounts/'+account+endpoint;
    const form=body instanceof FormData;
    const call=()=>fetch(url,{redirect:'error',method:post?'POST':'GET',cache:'no-store',
      headers:{authorization:'Bearer '+auth,...(post&&!form?{'content-type':'application/json'}:{})},
      ...(post?{body:form?body:JSON.stringify(body)}:{}),signal:AbortSignal.timeout(45000)});
    let r=await call();
    if(!post&&r.status===401){await r.body?.cancel().catch(()=>{});auth=token(wrangler);r=await call();}
    if(!r.ok){await r.body?.cancel().catch(()=>{});throw Error((post?'CLOUDFLARE_MUTATION_NOT_CONFIRMED_':'CLOUDFLARE_READ_FAILED_')+r.status);}
    const json=await r.json();
    assert.ok(json.success===true&&json.result,'CLOUDFLARE_RESULT_INVALID');
    return json.result;
  };
}
async function anonymousEdge(){
  const read=(p,tag)=>{
    const raw=cmd('/usr/bin/curl',['--disable','--silent','--show-error','--compressed',
      '--no-location','--max-redirs','0','--proto','=https','--max-time','18',
      '--header','Cache-Control: no-cache','--write-out',edgeMarker+'%{http_code}\n%{content_type}\n%header{location}',
      origin+p],{tag:'EDGE_'+tag+'_REQUEST_FAILED',ms:22000});
    const response=parseEdge(raw);
    console.log('KC_BRAND64_EDGE_PROBE '+JSON.stringify({phase,check:tag,status:response.status,
      redirect:Boolean(response.location),json:/^application\/json/i.test(response.type??'')}));
    return response;
  };
  for(const [p,tag] of [[route,'OWNER_PAGE'],['/api/owner/md/product-research','OWNER_API']]){
    ownerGate(read(p,tag));
  }
  return healthGate(read('/__kc/health','HEALTH'));
}
async function run(){
  const prep=prepareRunner();
  let p=readPr(),main=ref(app);
  assert.ok(p.merged||p.state==='open','PR_NOT_OPEN');
  const testedTree=stage(p,main);
  const config='wrangler.next-kc.staging.jsonc';
  const wrangler=deps();
  const out=path.join(dir,'bundle');
  const bundleFile=path.join(out,'worker.js');
  phase='WORKER_CANDIDATE';
  if(resume===passedCandidate.directory&&testedTree===passedCandidate.tree&&fs.existsSync(bundleFile)&&
    sha(fs.readFileSync(bundleFile))===passedCandidate.bundle){
    console.log('KC_BRAND64_REUSED_VERIFIED_BUNDLE');
  }else{
    cmd(process.execPath,['--test','tests/kc-v1-md-source-bridge.test.mjs',
      'tests/kc-v1-md-weekly-diff.test.mjs','tests/kc-v1-md-product-research.test.mjs'],
      {cwd:source,tag:'OWNER_MD_REGRESSION_FAILED',visible:true,ms:180000});
    cmd(wrangler,['deploy','--dry-run','--config',config,'--outdir',out],
      {cwd:source,tag:'WORKER_BUNDLE_DRY_RUN_FAILED',visible:true,ms:240000});
  }
  await fixture(prep);
  const bytes=fs.readFileSync(path.join(out,'worker.js'));
  assert.ok(bytes.length>1000,'WORKER_BUNDLE_EMPTY');
  assert.ok(fs.readdirSync(out).every(x=>['worker.js','worker.js.map','README.md'].includes(x)),
    'UNREVIEWED_WORKER_MODULES');
  const digest=sha(bytes);
  phase='CLOUDFLARE_BASELINE';
  const api=releaseCloud(wrangler);
  const active=async()=>{const v=(await api('/deployments')).deployments?.[0];assert.ok(uuid.test(v?.id),'ACTIVE_DEPLOYMENT_UNKNOWN');return v;};
  const before=await active();
  console.log('KC_BRAND64_ACTIVE_TRAFFIC '+JSON.stringify({deployment:before.id,
    percentages:Array.isArray(before.versions)?before.versions.map(v=>v?.percentage??null):null}));
  const old=verifyTraffic(before);
  const deployed=await api('/versions/'+old);
  const oldSource=deployed.annotations?.['workers/commit_sha'];
  const ancestor=p.merged?apiGh('repos/'+app+'/git/commits/'+main).parents?.[0]?.sha:main;
  console.log('KC_BRAND64_ACTIVE_BASELINE '+JSON.stringify({deployment:before.id,version:old,source:oldSource,main,
    traffic:traffic(before).map(v=>v.percentage)}));
  assert.ok(commit.test(oldSource??'')&&[ancestor,main].includes(oldSource),'UNRELATED_MAIN_CHANGE_NOT_LIVE');
  phase='ACTIVE_VERSION_RESOURCES';
  const runtime=deployed.resources?.script_runtime;
  assert.ok(runtime?.compatibility_date&&Array.isArray(runtime.compatibility_flags),'WORKER_RUNTIME_INVALID');
  const preserve=bindings(deployed.resources.bindings);
  assert.ok(preserve.some(b=>b.name==='KC_V1_OWNER_MD_DAILY_READ_ENABLED'&&b.text==='true')&&
    preserve.some(b=>b.name==='KC_V1_OWNER_MD_LIVE_SOURCE_ENABLED'&&b.text==='true'),'OWNER_MD_POLICY_CHANGED');
  const sections=()=>Promise.all(['/settings','/script-settings','/subdomain'].map(x=>api(x)));
  const clean=([{annotations,...s},script,subdomain])=>[s,script,subdomain];
  phase='CLOUDFLARE_SETTINGS';
  const initial=await sections();
  same(bindings(initial[0].bindings),preserve,'LIVE_BINDINGS_CHANGED');
  phase='ANONYMOUS_BASELINE';
  const healthAccess=await anonymousEdge();
  console.log('KC_BRAND64_HEALTH_ACCESS '+healthAccess);
  const protect=async vacancy=>{
    const x=await active();
    assert.equal(x.id,vacancy.id,'CONCURRENT_DEPLOYMENT_CHANGED');
    same(traffic(x),traffic(vacancy),'CONCURRENT_TRAFFIC_CHANGED');
    same(clean(await sections()),clean(initial),'WORKER_SETTINGS_CHANGED');
  };
  const moduleDigest=async id=>{
    const v=await api('/@/versions/'+id+'?include=modules');
    assert.ok(v.id===id&&v.modules?.length===1&&v.modules[0].name==='worker.js','UPLOADED_MODULE_INVALID');
    return sha(Buffer.from(v.modules[0].content_base64,'base64'));
  };
  record('release-baseline',{version:old,deployment:before.id,source:oldSource,bundleSha256:digest});
  phase='GITHUB_MERGE';
  if(!p.merged){
    await protect(before);
    assert.equal(ref(app),main,'MAIN_MOVED_BEFORE_MERGE');
    p=readPr();
    if(p.draft)cmd(ghPath,['pr','ready',String(pr),'--repo',app],{tag:'PR_READY_FAILED'});
    const result=apiGh('repos/'+app+'/pulls/'+pr+'/merge',['--method','PUT','-f','sha='+ownerHead,
      '-f','merge_method=merge','-f','commit_title=Merge PR #989: Read M1 product observations in Owner [skip ci]']);
    assert.ok(result.merged&&commit.test(result.sha),'MERGE_NOT_CONFIRMED');
    p=readPr();
    assert.equal(result.sha,p.merge_commit_sha,'MERGE_SOURCE_NOT_CONFIRMED');
    main=result.sha;
  }
  assert.equal(ref(app),main,'MAIN_MOVED_AFTER_MERGE');
  git(['fetch','--depth=1','--no-tags','https://github.com/'+app+'.git','refs/heads/main']);
  assert.equal(git(['rev-parse','FETCH_HEAD']),main,'MAIN_FETCH_CHANGED');
  assert.equal(git(['rev-parse','FETCH_HEAD^{tree}']),testedTree,'MERGED_TREE_DIFFERS_FROM_TESTED_BUNDLE');
  record('merged-source',{main,tree:testedTree});
  let releaseId=old,deployment=before.id;
  if(oldSource!==main){
    phase='WORKER_UPLOAD';
    await protect(before);
    const meta={main_module:'worker.js',compatibility_date:runtime.compatibility_date,
      compatibility_flags:runtime.compatibility_flags,usage_model:runtime.usage_model,bindings:preserve,
      annotations:{'workers/commit_sha':main,'workers/tag':main,'workers/message':'PR #989: Owner Brand64 M1 reader'}};
    const form=new FormData();
    form.set('worker.js',new Blob([bytes],{type:'application/javascript+module'}),'worker.js');
    form.set('metadata',new Blob([JSON.stringify(meta)],{type:'application/json'}),'metadata.json');
    record('upload-intent',{source:main,digest});
    releaseId=(await api('/versions?bindings_inherit=strict',form)).id;
    assert.ok(uuid.test(releaseId)&&releaseId!==old,'UPLOAD_NOT_CONFIRMED');
    record('uploaded',{source:main,digest,version:releaseId});
    const latest=await api('/versions/'+releaseId);
    assert.equal(latest.annotations?.['workers/commit_sha'],main,'UPLOADED_SOURCE_CHANGED');
    same(bindings(latest.resources.bindings),preserve,'UPLOADED_BINDINGS_CHANGED');
    same(latest.resources.script_runtime,runtime,'UPLOADED_WORKER_RUNTIME_CHANGED');
    assert.equal(await moduleDigest(releaseId),digest,'UPLOADED_BUNDLE_CHANGED');
    await protect(before);
    assert.equal(ref(app),main,'MAIN_MOVED_BEFORE_DEPLOY');
    record('deploy-intent',{old,releaseId,source:main});
    phase='WORKER_DEPLOY';
    deployment=(await api('/deployments',{strategy:'percentage',
      versions:[{version_id:releaseId,percentage:100}]})).id;
    assert.ok(uuid.test(deployment),'DEPLOYMENT_NOT_CONFIRMED');
    record('deployed',{deployment,version:releaseId,source:main});
    try{
      phase='DEPLOYED_WORKER_READBACK';
      const d=await active();assert.equal(d.id,deployment,'DEPLOYMENT_RACE');verifyTraffic(d,releaseId);
      same(clean(await sections()),clean(initial),'DEPLOYED_WORKER_SETTINGS_CHANGED');
      for(let i=0;;i++){
        try{
          assert.equal(await anonymousEdge(),healthAccess,'HEALTH_ACCESS_POLICY_CHANGED');
          break;
        }catch(e){if(i===3)throw e;await delay(3000);}
      }
    }catch(e){
      const d=await active();
      if(d.id===deployment){
        const undo=(await api('/deployments',{strategy:'percentage',
          versions:traffic(before)})).id;
        assert.ok(uuid.test(undo),'ROLLBACK_NOT_CONFIRMED');
        const rolled=await active();
        assert.equal(rolled.id,undo,'ROLLBACK_DEPLOYMENT_CHANGED');verifyTraffic(rolled,old);
        record('rolled-back',{undo,old});
      }
      throw e;
    }
  }
  const now=await active();assert.equal(now.id,deployment,'ACTIVE_RELEASE_CHANGED');verifyTraffic(now,releaseId);
  assert.equal((await api('/versions/'+releaseId)).annotations?.['workers/commit_sha'],main,'ACTIVE_SOURCE_CHANGED');
  assert.equal(await anonymousEdge(),healthAccess,'HEALTH_ACCESS_POLICY_CHANGED');
  console.log('KC_BRAND64_OWNER_WORKER_VERIFIED '+JSON.stringify({main,version:releaseId,deployment}));
  phase='SAVED_DATA_PUBLICATION';
  const permanent=path.join(runtimePath,'brand64_macos.py');
  const newFile=permanent+'.new-'+process.pid;
  fs.copyFileSync(prep.temp,newFile);fs.chmodSync(newFile,0o700);fs.renameSync(newFile,permanent);
  if(getReceipt().status!=='REMOTE_FEED_READBACK_PASS')
    cmd('/usr/bin/python3',['-B',permanent,'--resume',runId],
      {tag:'SAVED_DATA_PUBLICATION_FAILED',visible:true,ms:300000});
  const receipt=getReceipt();
  assert.ok(receipt.status==='REMOTE_FEED_READBACK_PASS'&&receipt.manifest_sha256===expectedManifest,
    'PRODUCT_SNAPSHOT_READBACK_NOT_CONFIRMED');
  record('released',{main,version:releaseId,deployment,feed:receipt.remote_commit,date:receipt.date,
    observedProducts:receipt.observed_products,cumulativeProducts:receipt.product_count});
  console.log('KC_BRAND64_RELEASE_READBACK_PASS '+JSON.stringify({main,version:releaseId,deployment,
    feed:receipt.remote_commit,observedProducts:receipt.observed_products,cumulativeProducts:receipt.product_count,
    ownerBrowserVerified:false,scheduleChanged:false}));
}
run().catch(error=>{
  const first=String(error?.message??'').split('\n')[0];
  const token=/^[A-Z][A-Z0-9_]+$/.test(first)?first:
    (/^[A-Z][A-Z0-9_]+$/.test(error?.cause?.code??'')?error.cause.code:
      (error?.name==='TimeoutError'?'REQUEST_TIMED_OUT':'CHECK_RELEASE_EVIDENCE'));
  const match=String(error?.stack??'').match(/KC_Owner_Brand64_M1_Release\.mjs:([0-9]+):[0-9]+/);
  try{record('failure',{phase,reason:token,line:match?Number(match[1]):null});}catch{}
  console.error('KC_BRAND64_RELEASE_STOPPED '+phase+' '+token);
  process.exitCode=1;
});
