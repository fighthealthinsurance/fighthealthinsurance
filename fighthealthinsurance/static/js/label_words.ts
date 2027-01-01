// Words that follow "Dear", "Patient" or "Member:" in a letter and are not
// somebody's name: "Dear Appeals Department", "Patient Responsibility", "the
// patient was seen". The lists are in lower case.

// Words that make a salutation or a label generic, or show it is about a
// provider, a company or a team rather than a person. Kept to words no one
// is named, so "May" and "Holder" still count.
export const NOT_A_NAME = new Set([
  "and", "or", "of", "the", "to", "whom", "concern", "for", "our", "your",
  "member", "members", "valued", "sir", "madam", "provider", "providers", "patient",
  "patients", "customer", "subscriber", "policyholder", "cardholder", "beneficiary",
  "enrollee", "participant", "applicant", "insured", "guardian", "colleague", "doctor",
  "dr", "physician", "prescriber", "nurse", "team", "staff", "office", "plan", "health",
  "insurance", "benefit", "benefits", "claim", "claims", "department", "dept", "services",
  "appeals", "representative", "authorized", "administrator", "manager", "coordinator",
  "specialist", "director", "reviewer", "facility", "pharmacy", "hospital", "medical",
  "clinic", "inc", "llc", "company", "corporation", "account", "id", "dob", "policy",
  "covered", "recipient", "practitioner", "healthcare", "professional", "committee",
  "utilization", "management", "medicaid", "medicare",
]);

const TITLES = "mr mrs ms miss mx";

// The short words of any sentence. Also what a half typed name ("A", "An")
// takes out of a letter by mistake (isOrdinaryWord).
const LITTLE_WORDS =
  "a about after all also am an and any are as at be been before being but by can cannot could did do does during " +
  "each either else ever every for from had has have he her here him his how i if in into is it its me more most my " +
  "no nor not now of on once one only or other our out over own per please she should since so some such than thank " +
  "thanks that the their them then there these they this those through to too under until up upon us was we were what " +
  "when where whether which while who whose why will with within without would yes you your";

// What a letter says a patient did, is or has.
const AFTER_PATIENT =
  "access account activation admission advocacy advocate advocates age agreement aid appeal appeals appears arrived " +
  "assistance authorization balance billing bed became began benefited benefits came care cared census center " +
  "centered centric charge chart choice class communication complains consent contact continues copay cost costs data " +
  "date days declined demographics denies details developed diagnosis did died directed discharge education eligibility " +
  "encounter engagement evaluation exam expense experience experiences failed failure feels fell financial focused form " +
  "forms found gave gender gets goes got group had handbook harm health history home identification identifier information " +
  "instructions intake interview is label lacks last leaflet level liability liaison lives load made medical medication " +
  "met monitoring must name names navigator need needs notes notice notification number obligation outcome outcomes " +
  "paid participation pays payment pool population portal portion preference preferences presents presented privacy procedure " +
  "profile program progress protection protections questionnaire ran received receives record records referral registration " +
  "relations reports representation requires responded response responsibilities responsibility responsible review rights risk " +
  "room safety said satisfaction saw says self sees sent service services setting severity sex share shows signature " +
  "specific stated states statement status stay stays still stopped stops suffers summary support survey surgery takes " +
  "therapy told took transfer transport treatment tries type underwent uses visit visits volume wants went work wrote";

// These are somebody's name with a capital ("Dear Bill", "Patient: An Le").
const NAMES_WITH_A_CAPITAL = new Set(["an", "be", "bill", "do", "i", "may", "my", "so", "will"]);

const words = (list: string): string[] => list.split(" ");
const ORDINARY = new Set(words(LITTLE_WORDS));
const NOT_NAMES = new Set(Array.from(NOT_A_NAME).concat(words(LITTLE_WORDS), words(TITLES)));
const NOT_NAMES_OF_PATIENTS = new Set(words(AFTER_PATIENT));
// "the patient jordan was seen": in lower case, a name is told from "the
// patient tried" by not looking like a verb.
const LIKE_A_VERB = new RegExp("^\\p{Ll}{3,}(?:ed|ing)$", "u");
const NAMES_LIKE_A_VERB = /(?:ahmed|hamm?ed|mmed)$/;

// label: what the word follows. After "Dear", "Page" is more likely a name than
// a heading, and only "patient" with no colon is a part of a sentence.
export function isNotAName(word: string, label: string): boolean {
  const lower = word.toLowerCase();
  if (NAMES_WITH_A_CAPITAL.has(lower)) {
    return word === lower;
  }
  return (
    NOT_NAMES.has(lower) ||
    (!/^dear/i.test(label) && NOT_NAMES_OF_PATIENTS.has(lower)) ||
    (/^pati?ents?\s/i.test(label) && LIKE_A_VERB.test(word) && !NAMES_LIKE_A_VERB.test(word))
  );
}

// A word that is in every letter, written as it is inside a sentence, or "A"
// or "I" alone. "Will" and "An" with a capital may be somebody.
export function isOrdinaryWord(text: string): boolean {
  return text === "A" || text === "I" || ORDINARY.has(text);
}
