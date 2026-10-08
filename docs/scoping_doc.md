# Scoping doc

_Not provided yet. CLAUDE.md lists this file as required reading, but no scoping
doc was shared when the repo was set up. Paste the team's scoping doc here._

## Phase one context (Fred), from the previous team's deliverables

Source: `env221/Fred - Food Donation Assistant (final)` (AI Studio applet export),
`env221/Food Bank Fred.pptx`, `env221/Donation information recived by Fred.xlsx`.

- Fred is a Gemini (`gemini-3-pro-preview`) chat bot for **donors**. It collects 18
  fields, confirms them with the donor, then calls a `submit_donation` tool that POSTs
  JSON to a Make.com webhook, which writes a Google Sheets row and sends an email.
- Fred's path is A (donor) → B (FBSJ coordinator). Getting to C (the agency) was
  listed as future work, and that's what this project builds.
- Fred's fields: donor_type, donor_name, contact_name, phone, email, city, zip,
  food_type, perishable, quantity, packaging, expiration, transport_preference,
  vehicle, special_equipment, preferred_date, safety_notes, photo_refs.
- Gaps against the FBSJ brief: Fred doesn't ask for pallets, weight, shelf life in
  days, condition (e.g. soft fruit), an inspection report, a 54 ft trailer, or a donor
  liftgate. Its values are free text ("5 dozen", "Tomorrow", "2 years"), so the matcher
  can't consume them directly.
- Fred collects donor names, phones, and emails. This project deliberately does not
  (see CLAUDE.md non-negotiables).
