#!/usr/bin/env node
const assert = require('node:assert/strict');
const fs = require('node:fs');
const window = {location:{hostname:'localhost',protocol:'http:'}};
new Function('window','location',fs.readFileSync(require('node:path').join(__dirname,'../rumble_rank/web/app.js'),'utf8'))(window,window.location);
const {comparisonModel,comparisonSvg,reportStats}=window.RumbleRank;
const recordings=[
 {stream:{title:'First <show>'},report:{alignment_at:100,alignment_basis:'live_start',max_gap_seconds:90},points:[{t:1,st:1,v:999},{t:100,st:2,v:0},{t:130,v:50},{t:400,v:100},{t:430,st:0,v:200}]},
 {stream:{title:'Later show'},report:{alignment_at:1000,alignment_basis:'live_start',max_gap_seconds:90},points:[{t:1030,st:2,v:25},{t:1060,v:45}]},
];
const model=comparisonModel(recordings,'v');
assert.deepEqual(model.lines[0].points.map(p=>p.value),[0,50,100]);
assert.deepEqual(model.lines[1].points.map(p=>p.t),[30,60],'late capture stays late, not shifted to zero');
assert.equal(model.lines[0].segments.length,2,'collection gap breaks line');
assert.equal(model.maxTime,300);
assert(!/NaN|Infinity/.test(comparisonSvg(model,'Viewers')));
assert.equal(reportStats({peak_viewers:0,average_viewers:0,likes_change:0})[0][1],'0');
assert.deepEqual(comparisonModel([{report:{alignment_at:1},points:[{t:1,st:1,v:9},{t:10,s:10,v:2}]}],'v').lines[0].points.map(p=>p.value),[2]);
assert.equal(comparisonModel(recordings,'l').lines[0].points.length,0);
console.log('PASS comparisons: alignment, late starts, gaps, waiting/ended exclusion, legacy starts, missing metrics, and zero.');
