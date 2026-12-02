import {readFileSync,writeFileSync,mkdirSync,copyFileSync} from 'node:fs';
import {resolve,join} from 'node:path';
import {createHash} from 'node:crypto';
const repo=resolve(process.argv[2]||'../truss');
const out=resolve(process.argv[3]||'output/semantic');mkdirSync(out,{recursive:true});
const selections=[['README.md',0],['docs/compiler/README.md',0],['docs/compiler/proof-checker.md',0],['docs/compiler/packages-and-evidence.md',170],['docs/compiler/native-verification.md',0],['docs/language/reference-library.md',0],['library/README.md',0],['compiler/main.truss',150],['compiler/package_command.truss',130],['bootstrap/src/main.rs',155],['library/collections/map/map.truss',0],['library/collections/map/inline/inline_map.truss',0],['programs/web-database/README.md',0],['programs/web-database/live/README.md',100],['truss.workspace',80]];
const sources=[];let input='Repository finiteloop/truss at c27fce4136056b6c9467ccf2158944f01163fb81. The following is a selected architectural evidence pack, not complete source coverage. Interpret only supplied source and label inference. Lines are original one-based source lines.\n';
for(const[path,limit]of selections){const raw=readFileSync(join(repo,path),'utf8');const lines=raw.split('\n');const chosen=limit?lines.slice(0,limit):lines;input+=`\n=== PATH ${path}; showing lines 1-${chosen.length} of ${lines.length} ===\n`+chosen.map((l,i)=>`${i+1}: ${l}`).join('\n')+'\n';sources.push({path,sha256:createHash('sha256').update(raw).digest('hex'),shownLines:chosen.length,totalLines:lines.length,truncated:chosen.length<lines.length});}
const bytes=Buffer.byteLength(input);if(bytes>196608)throw new Error('Native semantic input limit exceeded: '+bytes);
writeFileSync(join(out,'truss-architecture-input.txt'),input);
writeFileSync(join(out,'truss-architecture-input-manifest.json'),JSON.stringify({schema:'code-crawl-semantic-evidence-pack-v1',trussCommit:'c27fce4136056b6c9467ccf2158944f01163fb81',sourceSelection:'architectural sample; complete inventory is a separate deterministic artifact',bytes,sources},null,2)+'\n');
console.log(JSON.stringify({bytes,sources:sources.length,input:join(out,'truss-architecture-input.txt')}));
