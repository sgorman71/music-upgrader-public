"""Immediate import feedback uses native form submission, without real imports."""
import shutil
import subprocess
import unittest
from pathlib import Path


class PlanActionsTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node unavailable; browser feedback test runs locally')
    def test_click_disables_actions_and_prevents_second_submission(self):
        program = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const events = {}, windowEvents = {}, attributes = {};
const accept = {disabled:false,textContent:'Accept import'}, reject = {disabled:false};
const feedback = {textContent:''};
const form = {
 addEventListener:(name,fn) => events[name]=fn,
 getAttribute:name => attributes[name], setAttribute:(name,value) => attributes[name]=value,
 querySelector:selector => selector === 'button' ? accept : feedback,
 closest:() => ({querySelectorAll:() => [accept,reject]})
};
let prevented=0, reloads=0;
const context = {
 document:{querySelectorAll:()=>[form],querySelector:()=>attributes['aria-busy']==='true'?form:null},
 window:{addEventListener:(name,fn)=>windowEvents[name]=fn,location:{reload:()=>reloads++}}
};
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),context);
events.submit({preventDefault:()=>prevented++});
assert.strictEqual(prevented,0); // The first native POST still goes through.
assert.strictEqual(accept.disabled,true); assert.strictEqual(reject.disabled,true);
assert.strictEqual(accept.textContent,'Submitting…'); assert.ok(feedback.textContent.includes('Please wait'));
events.submit({preventDefault:()=>prevented++}); assert.strictEqual(prevented,1);
windowEvents.pageshow({persisted:true}); assert.strictEqual(reloads,0); assert.strictEqual(accept.disabled,true); assert.ok(feedback.textContent.includes('Refresh progress'));
'''
        script = Path(__file__).resolve().parents[1] / 'src/music_upgrader/static/plan-actions.js'
        subprocess.run(['node', '-e', program, str(script)], check=True, capture_output=True, text=True)
