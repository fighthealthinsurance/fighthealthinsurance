'use strict';
// Runs the OCR cleanup over texts and prints what it makes of them.
//
//   node ocr_cleanup_behaviour.cjs <compiled ocr_cleanup.js>
//
// Reads a JSON list of strings on stdin, writes a JSON list of the cleaned
// strings to stdout. The module touches no page, so none is faked.

const fs = require('fs');

const {cleanOCRText} = require(process.argv[2]);

process.stdout.write(JSON.stringify(JSON.parse(fs.readFileSync(0, 'utf8')).map(cleanOCRText)));
