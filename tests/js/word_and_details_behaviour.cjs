'use strict';
// What is read out of Word files, and what is taken out of medical records.
//
//   node word_and_details_behaviour.cjs <directory of the compiled modules>
//
// Reads {"word": [base64, ...], "details": [[text, known values], ...]} on
// stdin; writes the same keys with the results, a file that throws as null.

const fs = require('fs');
const path = require('path');

const dir = path.resolve(process.argv[2]);
const {docxText} = require(path.join(dir, 'docx_text.js'));
const {takeOutForGood} = require(path.join(dir, 'personal_details.js'));

const spec = JSON.parse(fs.readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify({
  word: spec.word.map((file) => {
    try {
      return docxText(new Uint8Array(Buffer.from(file, 'base64')));
    } catch (error) {
      return null;
    }
  }),
  details: spec.details.map(([text, known]) => takeOutForGood(text, known)),
}));
