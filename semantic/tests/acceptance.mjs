import {spawnSync} from 'node:child_process';
import {mkdtempSync, writeFileSync, readFileSync, existsSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {resolve, join} from 'node:path';
import assert from 'node:assert/strict';
const binary = resolve(process.argv[2] || 'semantic/build/aarch64-apple-darwin/code-crawl-truss-semantic');
const work = mkdtempSync(join(tmpdir(), 'truss-semantic-acceptance-'));
const document={title:'Fixture',summary:'Source evidence description',responsibilities:[],dependencies:[],risks:[],evidence:[{path:'sample.truss',line:1,reason:'Observed declaration'}],useCases:[],components:[]};
const source=join(work,'sample.truss');writeFileSync(source,'function main() -> UInt8 { 0 }\n');
const checkpoint=join(work,'checkpoint.json');
const provider=join(work,'provider');writeFileSync(provider,'#!/bin/sh\ncat >/dev/null\nprintf \'%s\\n\' \''+JSON.stringify(document)+'\'\n',{mode:0o700});
const invalid=join(work,'invalid-provider');writeFileSync(invalid,'#!/bin/sh\ncat >/dev/null\nprintf \'{"title":"missing fields"}\\n\'\n',{mode:0o700});
const failures=[];const checks=[];
function run(args,expected=0){const result=spawnSync(binary,args,{encoding:'utf8',timeout:20000});assert.equal(result.status,expected,`${args.join(' ')}: ${result.stderr}`);return result;}
function check(name,f){try{f();checks.push(name);}catch(e){failures.push({name,message:e.message});}}
check('accepts structured result and publishes checkpoint',()=>{const r=run(['file',provider,source,checkpoint,'sample.truss']);const out=JSON.parse(r.stdout);assert.equal(out.analysis.summary,document.summary);assert.match(out.inputSha256,/^[a-f0-9]{64}$/);assert.equal(readFileSync(checkpoint,'utf8'),r.stdout);});
check('resumes exact prompt without invoking unavailable provider',()=>{const r=run(['file','/missing/provider',source,checkpoint,'sample.truss']);assert.equal(r.stdout,readFileSync(checkpoint,'utf8'));});
check('source change invalidates checkpoint and records failure without replacing old artifact',()=>{const previous=readFileSync(checkpoint,'utf8');writeFileSync(source,'function main() -> UInt8 { 1 }\n');run(['file',invalid,source,checkpoint,'sample.truss'],28);assert.equal(readFileSync(checkpoint,'utf8'),previous);assert.equal(JSON.parse(readFileSync(checkpoint+'.error.json','utf8')).error,'invalid-provider-json');});
check('successful retry clears failure and updates hash',()=>{const previous=JSON.parse(readFileSync(checkpoint,'utf8'));const out=JSON.parse(run(['file',provider,source,checkpoint,'sample.truss']).stdout);assert.notEqual(out.inputSha256,previous.inputSha256);assert.equal(existsSync(checkpoint+'.error.json'),false);});
check('requires complete JSON and all top-level schema fields',()=>{const f=join(work,'invalid.json');writeFileSync(f,'{"title":"missing"}');run(['validate',f],28);writeFileSync(f,JSON.stringify(document)+' trailing');run(['validate',f],28);});
check('rejects duplicate top-level keys',()=>{const f=join(work,'duplicate.json');writeFileSync(f,JSON.stringify(document).replace('{','{"title":"duplicate",'));run(['validate',f],28);});
check('accepts Claude result envelope with escaped structured JSON',()=>{const wrapper=join(work,'envelope-provider');writeFileSync(wrapper,'#!/bin/sh\ncat >/dev/null\ncat <<\'JSON\'\n'+JSON.stringify({type:'result',result:JSON.stringify(document)})+'\nJSON\n',{mode:0o700});run(['architecture',wrapper,source,join(work,'architecture.json'),'sample']);});
check('rejects oversize input explicitly',()=>{const f=join(work,'oversize');writeFileSync(f,'x'.repeat(196609));run(['file',provider,f,join(work,'oversize.json'),'oversize'],20);});
const report={schema:'code-crawl-truss-semantic-acceptance-v1',binary,work,passed:checks.length,checks,failures};console.log(JSON.stringify(report,null,2));if(failures.length)process.exitCode=1;
