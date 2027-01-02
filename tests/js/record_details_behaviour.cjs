'use strict';
// Runs removeRecordDetails over [text, known values] pairs.
//
//   node record_details_behaviour.cjs <compiled record_details.js>
//
// Reads a JSON list of pairs on stdin, writes a JSON list of the results.

const fs = require('fs');

const {removeRecordDetails} = require(process.argv[2]);

const pairs = JSON.parse(fs.readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(pairs.map(([text, known]) => removeRecordDetails(text, known))));
