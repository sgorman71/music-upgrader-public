"""Candidate selection survives live result refreshes without a JS dependency."""
import shutil
import subprocess
import unittest
from pathlib import Path


class CandidateSelectionTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is unavailable; browser selection check runs locally')
    def test_selection_is_restored_saved_and_cleared_on_plan_creation(self):
        program = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const boxes = [{value:'7', checked:false}, {value:'8', checked:false}];
const events = {}, saved = {'music-upgrader-candidates-scan':'["7"]'};
const form = {querySelectorAll:() => boxes, addEventListener:(event,fn) => events[event] = fn};
let reloads = 0, refresh, delay, running='true';
const context = {
 document:{getElementById:id => id === 'candidate-state' ? {dataset:{scanId:'scan',running}} : form},
 sessionStorage:{getItem:key => saved[key], setItem:(key,value) => saved[key]=value, removeItem:key => delete saved[key]},
 window:{location:{reload:() => reloads++}}, setTimeout:(fn,ms) => {refresh=fn;delay=ms}
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);
assert.strictEqual(delay,5000);
assert.strictEqual(boxes[0].checked, true);
boxes[1].checked=true; events.change();
assert.deepStrictEqual(JSON.parse(saved['music-upgrader-candidates-scan']), ['7','8']);
refresh(); assert.strictEqual(reloads, 1);
events.change({target:{getAttribute:()=>'candidate-filters'}});
refresh(); assert.strictEqual(reloads, 1);
events.submit(); assert.strictEqual(saved['music-upgrader-candidates-scan'], undefined);
running='false';vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);assert.strictEqual(delay,30000);
'''
        script = Path(__file__).resolve().parents[1] / 'src/music_upgrader/static/candidates.js'
        subprocess.run(['node', '-e', program, str(script)], check=True, capture_output=True, text=True)
