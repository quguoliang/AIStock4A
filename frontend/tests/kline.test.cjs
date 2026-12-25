const test = require('node:test');
const assert = require('node:assert/strict');
const {indicators} = require('../kline.js');
const dates = Array.from({length:61},(_,i)=>String(i));
const data = {dates, bars:dates.map((_,i)=>[99+i,100+i,99+i,101+i])};
test('RS60 uses both matching dates and never fills absent prices',()=>{
  assert.equal(indicators('RS',data,{0:200,60:220}).RS60[60],50);
  assert.equal(indicators('RS',data,{0:200}).RS60[60],null);
  assert.equal(indicators('RS',data,{1:200,60:220}).RS60[59],null);
});
test('BOLL population variance and window boundaries',()=>{
  const {MID,UP,LOW}=indicators('BOLL',data);
  assert.equal(MID[18],null);
  assert.equal(MID[19],109.5);
  assert.ok(Math.abs(UP[19]-LOW[19]-4*Math.sqrt(33.25))<1e-10);
});
test('RSI, KDJ, MACD initialization and direction',()=>{
  const {RSI6}=indicators('RSI',data);
  assert.equal(RSI6[5],null);
  assert.equal(RSI6[6],100);
  const {K}=indicators('KDJ',data);
  assert.equal(K[7],null);
  assert.equal(K[8],190/3);
  const {DIF,DEA,MACD}=indicators('MACD',data);
  assert.equal(MACD[0],0);
  assert.ok(DIF[1]>0 && DIF[1]>DEA[1]);
  assert.equal(MACD[1],2*(DIF[1]-DEA[1]));
});
