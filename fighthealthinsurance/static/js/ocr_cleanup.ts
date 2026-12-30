// Repairs the misreads OCR makes most often on denial letters: "MR1" for
// "MRI", "HbAlc" for "HbA1c", "rnedically" for "medically", "CPT 7O553" for
// "CPT 70553". Everything downstream (the code extractor, the appeal prompt,
// "Remove PII"'s "Patient:" rules) looks for the right spelling.
//
// The text belongs to a patient and is about to be quoted at their insurer,
// so a wrong "repair" is worse than a misread. Every rule here keeps to that:
//
//  - Only lookalike glyphs are swapped (0/O, 1/l/I, 5/S, rn/m), and only
//    where the result is the one thing the text can have been: a term listed
//    below, or a code or dose whose shape allows nothing else there. This is
//    not a spell checker, and there is no nearest-match guessing.
//  - One valid value is never turned into another. "P05" and "D05" are ICD-10
//    codes as well as lookalikes of POS and DOS, so they stay; so does a
//    misread digit that is still a digit (3 for 8), which nothing can detect.
//  - Member, claim and group numbers are left exactly as read.
//
// Only for OCR output. A PDF's own text layer is exact and must not pass
// through here. Nothing is logged: the text is the person's letter.
//
// No lookbehind in the patterns: Safari before 16.4 cannot parse it, and a
// pattern that does not parse stops the whole bundle from loading.

// Written as they should read. A misread is matched by folding lookalikes
// together (foldAcronym), so only terms with an I, O, S, 0 or 1 in them do
// anything here.
const ACRONYMS = [
  // Insurance and law
  "HMO", "PPO", "EPO", "POS", "EOB", "EOC", "SPD", "COB", "DOB", "DOS", "NPI",
  "IRO", "DOI", "DOL", "CMS", "HHS", "HIPAA", "ERISA", "COBRA", "CHIP", "SSDI",
  "HCPCS", "ICD",
  // Imaging, tests and treatment
  "MRI", "MRIs", "IV", "IVF", "IUI", "ICSI", "IVIG", "SCIG", "IMRT", "SBRT",
  "ICU", "NICU", "PICU", "BMI", "SSRI", "SSRIs", "SNRI", "SNRIs", "PPI", "PPIs",
  "NSAID", "NSAIDs", "TMS", "PTSD",
  // Conditions
  "HIV", "COVID", "COPD", "IBD", "IBS", "PCOS", "OSA", "OCD", "GI", "UTI",
];

// Words whose misreads matter: headings, the reason for the denial, and the
// labels other code looks for. Each must be long enough that folding it can
// not land on a different real word. "medial", "ileum"/"ilium" and
// "modern"/"modem" are the kind of thing that must never be added.
const WORDS = [
  // The plan and the person
  "insurance", "insurer", "insured", "member", "members", "subscriber",
  "patient", "patients", "policy", "policyholder", "beneficiary", "enrollee",
  "medicare", "medicaid", "coinsurance", "deductible", "copayment",
  // The decision
  "claim", "claims", "denial", "denials", "decision", "determination",
  "authorization", "authorized", "precertification", "coverage", "covered",
  "noncovered", "exclusion", "exclusions", "limitation", "limitations",
  "benefits", "eligible", "eligibility", "utilization", "criteria",
  "criterion", "guideline", "guidelines", "formulary", "nonformulary",
  "information", "documentation", "submitted", "submission", "payment",
  "reimbursement", "reconsideration", "grievance", "external", "internal",
  "independent", "expedited",
  // The reason
  "medical", "medically", "necessary", "necessity", "experimental",
  "investigational", "cosmetic", "clinical", "clinically", "appropriate",
  // The care
  "treatment", "treatments", "medication", "medications", "medicine",
  "prescription", "procedure", "procedures", "diagnosis", "diagnoses",
  "diagnostic", "physician", "physicians", "provider", "providers",
  "hospital", "hospitalization", "inpatient", "outpatient", "surgical",
  "radiology", "oncology", "imaging", "infusion", "injection", "injections",
  "insulin", "rehabilitation", "physical", "occupational", "behavioral",
  "residential", "condition", "conditions", "symptoms", "syndrome", "chronic",
  "disease", "disorder", "arthritis", "rheumatoid", "psoriasis", "colitis",
  "sclerosis", "carcinoma", "lumbar", "spinal", "hemoglobin", "vitamin",
];

function foldAcronym(token: string): string {
  return token.replace(/[1l]/g, "I").replace(/0/g, "O").replace(/5/g, "S");
}

function foldWord(token: string): string {
  return token
    .toLowerCase()
    .replace(/rn/g, "m")
    .replace(/[1l]/g, "i")
    .replace(/0/g, "o")
    .replace(/5/g, "s");
}

function foldedIndex(terms: string[], fold: (term: string) => string): Map<string, string> {
  const index = new Map<string, string>();
  terms.forEach((term) => index.set(fold(term), term));
  return index;
}

const ACRONYM_BY_FOLD = foldedIndex(ACRONYMS, foldAcronym);
const WORD_BY_FOLD = foldedIndex(WORDS, foldWord);

function repairedAcronym(token: string): string | null {
  const term = ACRONYM_BY_FOLD.get(foldAcronym(token));
  if (term === undefined || term === token) {
    return null;
  }
  // Two letters must have survived, or it may be a code: P05, D05.
  if (token.replace(/[^A-Za-z]/g, "").length < 2) {
    return null;
  }
  // In three characters a leading 1 may be a count ("1CD of images") and a 5
  // a real digit ("PO5"); in four or more there is nothing else to be.
  if (term.length < 4 && (token[0] === "1" || token.indexOf("5") >= 0)) {
    return null;
  }
  return term;
}

function repairedWord(token: string): string | null {
  const lower = token.toLowerCase();
  const term = WORD_BY_FOLD.get(foldWord(token));
  // The right letters in odd case are not a misread.
  if (term === undefined || term === lower) {
    return null;
  }
  // A capital inside a small-letter word is a name styled that way
  // ("Med1Care"), not Medicare misread. l, I and O do not count: they are the
  // lookalikes, as in "DENlAL" and "CIaim".
  if (/[a-km-z]/.test(token) && /.[A-HJ-NP-Z]/.test(token)) {
    return null;
  }
  // The case is read off the letters that are not themselves lookalikes.
  const sure = token.replace(/[0-9lIO]/g, "");
  if (sure !== "" && sure === sure.toUpperCase()) {
    return term.toUpperCase();
  }
  // A small i has a dot and is not misread as l, so "lnsurance" was
  // "Insurance"; and a capital I standing where an l goes was a small l.
  const capital =
    term[0] === "i" ? token[0] !== "i" : /[A-Z]/.test(token[0]) && token[0] !== "I" && token[0] !== "O";
  return capital ? term[0].toUpperCase() + term.slice(1) : term;
}

// Text that runs up to an ID on the same line or the one before: "Member ID:",
// "Claim #", "Group No. ABC123 ". What comes next is a number to copy, not a
// word to read.
const ID_LABEL_BEFORE =
  /(?:\b(?:id|no(?=[.:])|num|number|ref|reference|claim|case|member|subscriber|group|policy|auth|authorization)\b\.?|#)[\s:#.]*(?:[A-Z0-9-]*\d[A-Z0-9-]* )*$/i;
// Enough for the longest label and an ID in groups.
const ID_LABEL_REACH = 60;

// Joined to digits by punctuation: "MR1-20394", "88/HM0", "A1.HM0".
function isJoinedToDigits(text: string, start: number, end: number): boolean {
  return /\d[-_/.#]$/.test(text.slice(Math.max(0, start - 2), start)) || /^[-_/.#]\d/.test(text.slice(end, end + 2));
}

function followsAnIdLabel(text: string, start: number): boolean {
  return ID_LABEL_BEFORE.test(text.slice(Math.max(0, start - ID_LABEL_REACH), start));
}

// Web and email addresses are copied, not read.
const ADDRESS = /@|:\/\/|^www\.|\.(?:com|org|gov|net|edu|us|health)\b/i;

function repairTerms(text: string): string {
  return text.replace(/\S+/g, (chunk: string, chunkStart: number) => {
    if (ADDRESS.test(chunk)) {
      return chunk;
    }
    return chunk.replace(/[A-Za-z0-9]+/g, (token: string, at: number) => {
      const word = repairedWord(token);
      const repaired = word ?? repairedAcronym(token);
      const start = chunkStart + at;
      if (repaired === null || isJoinedToDigits(text, start, start + token.length)) {
        return token;
      }
      // A label is often followed by a plain word ("Member lnformation"), so
      // a word is taken for an ID there only when it has a digit in it.
      const mayBeAnId = word === null || /\d/.test(token);
      return mayBeAnId && followsAnIdLabel(text, start) ? token : repaired;
    });
  });
}

// "AIC" is also an ambulatory infusion center and a claims examiner's
// designation, so it is A1c only when a lab value follows: "AIC of 9", "AIC
// was 7.4%", "AIC > 9". "2.5 miles", "15% less" and "12 Oak Street" are about
// the center.
const TO_LAB_VALUE =
  /(?: (?:level|value|result|reading)s?)?(?: (?:of|is|was|at))?(?: (?:less than|greater than|above|below|over))?[ :=(<>≤≥]{0,3}/;
const LAB_VALUE =
  /\d{1,2}(?:\.\d+(?: ?%)?| ?%)(?!\d| ?%| (?:miles?|less|lower|cheaper|more|higher)\b)|\d{1,2}(?! ?[A-Za-z\d%]|[.,/-]\d)/;
const A1C_WITH_VALUE = new RegExp(`\\bAI[cC]\\b(?=${TO_LAB_VALUE.source}(?:${LAB_VALUE.source}))`, "g");

// Terms with a digit in them, where the letter is the misread. Each pattern
// spells out enough of the term that nothing else fits. The ICD-10 label
// comes first: the code repair below looks for it. With one group in the
// pattern, "$110" is the group and then 10.
const MIXED_TERMS: [RegExp, string][] = [
  [/\b[I1l]CD([- ]?)[1Il][0Oo]\b/g, "ICD$110"],
  [/\bH(g?)bA[lI1][cC]\b/g, "H$1bA1c"],
  [A1C_WITH_VALUE, "A1c"],
  // "Alc" alone may be short for alcohol.
  [/\b(hemoglobin|glycated|glycosylated) A[lI][cC]\b/gi, "$1 A1c"],
  [/\b(vitamin B-?)[lI]2\b/gi, "$112"],
  [/\bGLP(-?)[lI]\b/g, "GLP$11"],
  [/\bPD-L[lI]\b/g, "PD-L1"],
  [/\bPD-[lI]\b/g, "PD-1"],
  [/\bBRCA[lIL]\b/g, "BRCA1"],
  [/\bFEV[lI]\b/g, "FEV1"],
  [/\bCOVID-[lI]9\b/g, "COVID-19"],
  [/\bB[l1]PAP\b/g, "BiPAP"],
  // Spinal levels: "L4-LS", "L5-Sl".
  [/\bL4( ?[-/] ?)LS\b/g, "L4$1L5"],
  [/\bL[5S]( ?[-/] ?)S[1lI]\b/g, "L5$1S1"],
];

// "Type ll diabetes". One lone "l" could be 1 or I, so it stays.
// Any case is for the label only: a small i is not a misread numeral, and
// "phase ill-defined" is two words.
const ROMAN_AFTER = /\b(type|stage|phase|class)( )([Il]{2,3})\b/gi;

function repairMixedTerms(text: string): string {
  const repaired = MIXED_TERMS.reduce(
    (current, rule) => current.replace(rule[0], rule[1]),
    text,
  );
  return repaired.replace(
    ROMAN_AFTER,
    (match: string, word: string, space: string, numeral: string) =>
      /^[Il]+$/.test(numeral) ? word + space + numeral.replace(/l/g, "I") : match,
  );
}

// Codes are repaired only straight after a label that says which kind they
// are, since loose in the text "JO135" may be anything.
const CODE_LABEL =
  /\b(?:(CPT|HCPCS|procedure codes?|billing codes?)|(ICD-?10(?:-?CM)?|diagnosis codes?))(?![A-Za-z0-9]|-?PCS)(?:[ \t]*(?:®|\(s\)|codes?\b|is\b|are\b|[:#(]))*\s*/gi;
const LISTED_CODE = /^[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)?/;
// The rest of a hyphenated CPT modifier ("70553-26"), and what separates
// listed codes.
const MODIFIER = /^-[A-Z0-9]{2}(?![A-Za-z0-9])/;
const CODE_SEPARATOR = /^(?:\s*[,;/&]\s*(?:and |or )?|\s+(?:and|or|&)\s+)/;

function toDigits(misread: string): string {
  return misread.replace(/[Oo]/g, "0").replace(/[lI]/g, "1").replace(/S/g, "5").replace(/B/g, "8");
}

// How many characters were read as digits. A code needs some, so a word is
// never taken for one.
function digitCount(token: string): number {
  return token.replace(/\D/g, "").length;
}

function repairedProcedureCode(token: string): string | null {
  if (token.length !== 5 || digitCount(token) < 2) {
    return null;
  }
  // An S or B in front may be HCPCS's own letter or a misread 5 or 8.
  if (/^[SB]/.test(token)) {
    return token;
  }
  // CPT: four digits, then a digit or a category letter. HCPCS: a letter,
  // then four digits, and never I or O, so in front those are 1 and 0.
  const front = /^[OoIl]/.test(token) ? toDigits(token[0]) : token[0];
  const code = front + toDigits(token.slice(1));
  return /^(?:\d{4}[\dAFMTU]|[A-HJ-NP-V]\d{4})$/.test(code) ? code : null;
}

function repairedDiagnosisCode(token: string): string | null {
  if (digitCount(token) < 1) {
    return null;
  }
  // A letter, a digit, a digit or A/B, then up to four more. The front is
  // always a letter and the second always a digit. Past that ICD-10-CM uses
  // neither I nor O, but S is a real ending ("sequela"), so it stays.
  const code =
    token[0].replace("l", "I") +
    toDigits(token.slice(1, 2)) +
    token.slice(2, 3).replace(/[Oo]/, "0").replace(/[lI]/, "1").replace("S", "5") +
    token.slice(3).replace(/[Oo]/g, "0").replace(/[lI]/g, "1");
  return /^[A-Z]\d[\dAB](?:\.[\dA-Z]{1,4})?$/.test(code) ? code : null;
}

// Tesseract reads I10 (hypertension) as 110 more often than not. Every
// ICD-10-CM code starts with a letter, so under a label that says ICD-10 a
// leading 1 was an I, unless words follow that make it a count ("120 units").
// A capitalised word may be the diagnosis ("110 Essential hypertension"), so
// only a unit makes it a count in any case ("120 Tablets", "180-Day Supply"),
// and only on the same line: the next one may be a field ("Units: 4").
const COUNTED_AFTER = /^\s*[a-z%]/;
const UNIT_AFTER =
  /^[ \t-]*(?:units?|tablets?|capsules?|pills?|vials?|pens?|syringes?|patch(?:es)?|strips?|days?|weeks?|months?|hours?|visits?|sessions?|doses?|refills?|each|mg|mcg|ml|g|kg|iu)\b/i;

function withLetterInFront(token: string, after: string): string {
  const isCount = COUNTED_AFTER.test(after) || UNIT_AFTER.test(after);
  return /^1[0-9OolI]{2}(?:\.|$)/.test(token) && !isCount ? "I" + token.slice(1) : token;
}

function repairCodes(text: string): string {
  let out = "";
  let done = 0;
  CODE_LABEL.lastIndex = 0;
  for (let label = CODE_LABEL.exec(text); label !== null; label = CODE_LABEL.exec(text)) {
    const saysICD10 = /^ICD/i.test(label[2] ?? "");
    const repair = label[1] !== undefined ? repairedProcedureCode : repairedDiagnosisCode;
    let at = label.index + label[0].length;
    out += text.slice(done, at);
    done = at;
    // Every code in the list, up to the first thing that is not one.
    for (;;) {
      const token = LISTED_CODE.exec(text.slice(at, at + 20));
      if (token === null) {
        break;
      }
      const after = text.slice(at + token[0].length, at + token[0].length + 20);
      const code = repair(saysICD10 ? withLetterInFront(token[0], after) : token[0]);
      if (code === null) {
        break;
      }
      at += token[0].length;
      const modifier = MODIFIER.exec(text.slice(at, at + 4));
      out += code + (modifier === null ? "" : modifier[0]);
      at += modifier === null ? 0 : modifier[0].length;
      done = at;
      const separator = CODE_SEPARATOR.exec(text.slice(at, at + 20));
      if (separator === null) {
        break;
      }
      at += separator[0].length;
      out += separator[0];
      done = at;
    }
    CODE_LABEL.lastIndex = done;
  }
  return out + text.slice(done);
}

// A number, then its unit: "1O mg", "l0 mg", "O.5 mL", "8O%". At least one
// digit must have been read as one, and an O in front counts only before a
// decimal point, so "O2" stays oxygen. "meg" is left alone: it may have been
// mcg or mEq, and those are not the same dose. So is an l or I with a digit on
// each side: it may have been a slash ("5l325 mg", "1l2 tablet").
const MISREAD_AMOUNT =
  /(^|[\s(])((?:[Oo](?=\.)|[1-9lI])[0-9OolI]*(?:[.,][0-9OolI]+)*)( ?)(mg|mcg|kg|g|mL|ml|mm|cm|mmol|units?|tablets?|capsules?|%)(?![A-Za-z0-9])/g;
const MAYBE_SLASH = /[0-9OolI][lI][0-9Oo]/;
// The unit misread, after a number.
const MISREAD_UNIT = /(\d ?)(rng|rncg|rnL|rnl|mI|m1)(?![A-Za-z0-9])/g;
const MISREAD_PER_ML = /\b(mg|mcg|g|units?)\/(?:rnL|rnl|mI|m1)(?![A-Za-z0-9])/g;

function repairDoses(text: string): string {
  return text
    .replace(MISREAD_UNIT, (_match: string, number: string, unit: string) => {
      const repaired = unit.replace("rn", "m");
      return number + (/^m[lI1L]$/.test(repaired) ? "mL" : repaired);
    })
    .replace(MISREAD_PER_ML, "$1/mL")
    .replace(MISREAD_AMOUNT, (match: string, before: string, amount: string, space: string, unit: string) =>
      /\d/.test(amount) && /[OolI]/.test(amount) && !MAYBE_SLASH.test(amount)
        ? before + amount.replace(/[Oo]/g, "0").replace(/[lI]/g, "1") + space + unit
        : match,
    );
}

// Tesseract returns some letter pairs as one character, which no search for
// "certification" or "benefit" finds.
const LIGATURES: Record<string, string> = {
  "\ufb00": "ff",
  "\ufb01": "fi",
  "\ufb02": "fl",
  "\ufb03": "ffi",
  "\ufb04": "ffl",
};

export function cleanOCRText(text: string): string {
  const spelled = text.replace(/[\ufb00-\ufb04]/g, (pair) => LIGATURES[pair]);
  // Terms before codes, so a misread label is right when its codes are read.
  return repairDoses(repairCodes(repairMixedTerms(repairTerms(spelled))));
}
