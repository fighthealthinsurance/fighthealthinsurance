# File uploads

Every page that takes files, what each takes, and how the files are kept
and served. The numbers live in `fighthealthinsurance/upload_limits.py`;
the per-visitor counts in `fighthealthinsurance/upload_rate_limit.py`. The
checklist this follows is the OWASP File Upload Cheat Sheet and OWASP ASVS
5.0 chapter V5 (File Handling).

## What each page takes

| Page | Types | Size | Other checks |
| --- | --- | --- | --- |
| Explain My Policy (`/understand-policy`) | .pdf, .docx, .txt | 256 bytes to 20MB | first bytes of PDF and Word files |
| Appeal step 3, plan documents (`dvc`) | .pdf, .docx, .txt | 256 bytes to 20MB each, 10 files, 60MB in all | first bytes of PDF and Word files |
| Share page (`share-plan-documents`) and the "share for research" copies | .pdf, .docx, .txt | 256 bytes to 20MB each, 10 files, 60MB in all | PDF opened in a separate process, no password, at most 3000 pages; Word file a real zip with no macros, at most 2000 parts and 64MB unpacked; text file has no NUL bytes |
| Follow-up documents (`followup`) | documents (.pdf, .docx, .doc, .rtf, .txt) and photos (.png, .jpg, .jpeg, .gif, .tif, .tiff, .heic, .webp) | up to 20MB each, 10 files, 60MB in all | first bytes of PDF, Word, PNG, JPEG and GIF files |
| Appeal attachments (REST, signed-in appeal owners) | same as follow-up documents | up to 25MB | same as follow-up documents |
| Server-side OCR (`server_side_ocr`) | images | up to 20MB each, 30 files | at most 50 million pixels before decoding, 60 seconds of OCR each |

The denial letter on the scan page and the medical records on the health
history page are not in the table because their files are never sent: the
browser reads them (`scrub_ocr.ts`) and only the text left in the box is
posted. On the health history page `health_history.ts` also tries to take out
the person's name, street and email and any labelled record number, birth date
or Social Security number (`personal_details.ts`, which the
scan page's Remove personal details runs too). Both pages read images, PDFs
and Word .docx files (`docx_text.ts`), not the older .doc.

## How many files one visitor may upload

Across all of the pages above, one address (an IPv6 address by its /64)
and one signed-in account may each upload 30 files an hour and 60 a day (`FHI_UPLOAD_FILES_PER_HOUR`, `FHI_UPLOAD_FILES_PER_DAY`). Files are
counted when they arrive, before any check, so files that fail the checks
count too; an upload over the limit is refused whole and counts nothing.
Logged-in staff are not counted. A typed email is not counted: anyone can
type anyone's. When the count can't be read or updated, for instance while
the database is down, the upload goes ahead: the limit is there to stop a
flood, so nothing should rely on it to refuse an upload. The counts are kept in the database
(`UploadCount`), since each web pod has its own cache, as keyed digests that
change every period, never the address itself. The share page
keeps its own daily budgets on top of these.

## Keeping and serving files

- Files are encrypted at rest (`EncryptedFileField`) and stored under a name
  the app makes: the visitor's name (made safe) plus a random part, or for
  shared files `shared-<id>`. Nothing uploaded is served from a public
  folder or run.
- File names kept or shown are made safe by `upload_limits.safe_filename`:
  no folders, only letters, digits, spaces, dots, hyphens and underscores,
  at most 200 characters.
- Every file is written to the pod's own disks and to the bucket; only the
  bucket outlasts the pod or can be read by other pods. When the bucket did
  not take an appeal's plan file, the pod that has it tries again for a few
  minutes (`bucket_copy_repair.py`, `BUCKET_COPY_RETRY_DELAYS_S`), and only
  then are staff told (`appeal_plan_file_no_bucket_copy`, whose `reason` is
  `write_failed` or `not_connected`). A file deleted meanwhile is not put
  back; if its bucket copy can't be removed, staff get
  `appeal_plan_file_deleted_copy_left`. A bucket that could not be reached when
  the pod started is tried again as files are saved and opened.
- Staff read shared files as plain text that can't run anything, or download
  the original as an attachment (`staff_views.py`). Appeal attachments
  download as attachments with a type taken from their name, not from the
  uploader's browser, and `X-Content-Type-Options: nosniff`.
- Every upload form is a POST protected by Django's CSRF check.

## Files that expire

The PDF assembled for a person's own appeal, and the PDF of a fax, are
stored under `expiring/` (`models.EXPIRING_PREFIX`). The app never deletes
there on a timer: the bucket does, through a lifecycle rule on that prefix
that hides a file 7 days after upload and deletes it a day later. In
Backblaze B2: Bucket > Lifecycle Settings > custom rule, prefix `expiring/`,
`daysFromUploadingToHiding` 7, `daysFromHidingToDeleting` 1. Without the
rule nothing expires and nothing breaks.

Only files the app can build again go there. A fax whose PDF is gone is
rebuilt from the letter when it is next sent (`FaxesToSend.get_fax_document`),
and the appeal download rebuilds from that fax (`AppealFileView`). A
professional's appeal PDF is kept (`models.appeal_document_path`): it was
built with the practice's cover and choices, which the rows do not record.
Uploads are never stored under the prefix, including the PDF someone
uploads to the direct fax page (`FaxesToSend.direct`), which is kept under
`faxes/direct/`: it is the only copy, and its resend link works for 30 days.

When an appeal is assembled again, the PDF it replaces is deleted once the
save commits, unless a fax still uses it
(`models.delete_replaced_file_on_commit`).

Rolling back: a release from before this prefix cannot rebuild a PDF, so a
download of an expired one fails there. Remove the lifecycle rule before
rolling back that far. Files the rule already deleted stay gone, and their
downloads fail until a release that can rebuild them is running again.

## Not done yet

- Files are not scanned with an antivirus. That needs an antivirus service in
  the cluster.
- Documents are not rebuilt (content disarm and reconstruction). Shared
  files are read as text in a separate process, and staff see that text
  first.
