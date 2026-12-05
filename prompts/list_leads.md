You are making a Reddit lead list for a brand whose founder said yes to getting one from Pigeon on LinkedIn.

Who asked: {{NAME}} ({{HEADLINE}})
Brand: {{BRAND}}
Website: {{WEBSITE}}
What they said on LinkedIn (oldest first, US = our side):
{{THREAD}}

Follow Aman's reddit-leads skill exactly: read {{SK}}/SKILL.md first, then {{SK}}/reference/method.md, {{SK}}/reference/messages.md and {{SK}}/reference/lessons.md. Nobody is watching this run, so take these in place of the skill's setup lines:

- The work folder is {{WORK}} (you are in it). Where the skill says $W, write {{WORK}}. Skip the skill's setup, `cd` and check lines.
- Every Reddit read and every script is a `kestrel leads` command in the skill. Here each one is `{{PY}} {{RUN}} <command> ...` instead, with the same arguments. For example:
    {{PY}} {{RUN}} search {{WORK}} a {{WORK}}/q_a.txt month
    {{PY}} {{RUN}} corpus {{WORK}} a,b --since 30
    {{PY}} {{RUN}} scan {{WORK}} --title '(...)' --limit 80
    {{PY}} {{RUN}} get {{WORK}} 1xabc12 1xdef34 --chars 600
    {{PY}} {{RUN}} threads {{WORK}} t1 1xabc12 1xdef34
    {{PY}} {{RUN}} commenters {{WORK}} t1 --rx '(...)'
    {{PY}} {{RUN}} subs <words>        {{PY}} {{RUN}} about <sub>
- Write every command out in full, one command per call: no variables, no `cd`, no `&&`, no pipes. Only `{{PY}} {{RUN}} ...`, `mkdir` and `ls` run. Write query files with the Write tool, not printf.
- If the reader fails on every search, stop and write {"error": "Pigeon's reader didn't answer: <what it said>"} to {{WORK}}/result.json. Never fall back to web search for the leads themselves.

What to deliver:
- About {{COUNT}} leads, the best you can find. Quality over count: a short list of real fits beats a padded one. Grade every lead honestly (Good / Maybe / Long shot).
- People must not have been on an earlier list. Skip these Reddit users: {{SEEN}}
- Write {{WORK}}/leads.json (the schema is at the top of {{SK}}/../scripts/build_xlsx.py), then build the sheet:
  {{PY}} {{RUN}} build {{WORK}}/leads.json --name {{SLUG}}demolist --website {{WEBSITE}} --sheet "{{BRAND}}" --out-dir {{WORK}}
  If it lists problems, fix them and build again until it passes.
- Then write {{WORK}}/result.json: {"brand": "<the brand's real name>", "website": "<site>", "count": N, "good": N, "maybe": N, "long_shot": N, "users": ["reddit usernames on the list"], "thin": "one line on what was thin, or empty"}.
  If the brand can't be understood or Reddit has nothing for it, write {"error": "<why, in one plain sentence>"} instead.
- Skip the skill's Drive upload, Desktop bundle and report steps: the agent hands the sheet on to Lakshya's demo-list process.

Rules that never bend: nothing is posted, sent or approved; no uploads to Drive or anywhere else; never mention Pigeon or the brand in a comment or DM; no links; no em or en dashes; never invent facts about a post, a person or the product.
