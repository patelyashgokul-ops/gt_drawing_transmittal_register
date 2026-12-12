# Troubleshooting and support

## Registration and publication

| Symptom | What to check |
|---|---|
| Drawing number already exists | Include archived drawings in the project search. Reuse the existing drawing for another revision. Check case and whitespace. |
| Duplicate code or sequence | Open the complete revision history, choose an unused code and let Create Next Revision allocate the sequence. Reload after a concurrent edit. |
| File missing, unsupported or too large | Upload the original nonempty file to a draft. Check its real format and extension. Use PDF, DWG, DXF, PNG or JPEG up to 25 MiB. Renaming a file cannot convert it. For missing stored content, ask the administrator to verify the matching filestore backup. |
| Cannot approve or publish | Check the active company, native project access, drawing authorization and Drawing Manager role. Submit before approval. Publish only an approved revision newer in sequence than the current one. |
| Company or project access error | Select the issuing company and verify user membership, project ownership and the project's Drawing Authorized Users. Check company-specific disciplines and contact eligibility. Preserve historical ownership. |

## Sending and receipt

| Symptom | What to check |
|---|---|
| Invalid recipient | Check the individual, active dates, project, company and selected drawing or discipline scope. Prepare recipients again and review the exact pairs before issuing. |
| Stale draft | Compare the target with the current publication. Refresh revisions deliberately, review the changed assignments and confirm again. |
| Email missing or changed | Check the contact and distribution address against the issued snapshot. Correct the draft before issue. After issue, preserve the snapshot and arrange verified handover or a reviewed new issue if the address is wrong. |
| Portal account missing or access denied | Have an administrator grant portal access to the exact contact using standard Odoo access management. Check account status, issuing company and assignment. Sign out of any other account before reopening the link. |
| Mail failed or status uncertain | Inspect delivery history and Odoo's outgoing mail queue. Check the company sender, outgoing server, recipient and HTTPS base URL. Resolve transport problems before retrying. Investigate an uncertain result with the mail administrator before resending. |
| Superseded or cancelled download | Review the issue history. Request an authorized current issue from the controller. A historical link cannot retrieve a later file. |
| Duplicate acknowledgement | Reload the assignment and check the recorded contact, revision and date. A receipt for an older issue stays with that issue. For manual recording, ask a Drawing Manager to use the exact assignments and PDF, PNG or JPEG evidence. |
| Existing redistribution draft | Open the referenced draft. Review and issue it, or have the manager cancel an obsolete draft before preparing another. |
| Follow-up has no owner | Assign an active controller or drawing manager with company and project access to the distribution or drawing. Check the project manager fallback. Refresh distribution and check the daily job. |

## Dashboard and reports

Clear filters, check the enabled companies and open the project directly to confirm access. Refresh Distribution on the project, then refresh the dashboard. A percentage with no eligible records displays N/A. If the page remains blank, ask the administrator to check the web asset build and server logs.

If a PDF fails, narrow the report to one company and at most 1,000 rows. Check report permissions, the company's details, the server's PDF renderer and access from the renderer to Odoo's report URL. Compare against a standard Odoo PDF on the same server.

## Contact Golok Technology

Email patelyash.gokul@gmail.com with the addon version, Odoo build and edition, operating system, role, enabled companies, relevant configuration, steps, expected and actual results, timestamp with time zone and sanitized log excerpts. Use fictional record labels. Remove passwords, session cookies, tokens, private URLs, personal data and confidential files.
