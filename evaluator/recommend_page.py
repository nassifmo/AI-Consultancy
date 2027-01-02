"""The pages of one recommendation: a short page, the list of enquiries behind its numbers, and their records.

Each number on the short page is an average or a share over a list in ``enquiries.html``. Each enquiry in the
list opens its messages, its checks and the rows of the export behind them. Nothing here calculates a result
that the data files do not hold. The pages need no network and run no script.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
from html import escape
import re

from .causes import WHERE
from .economics import tariff_key
from .exports import ALL_TABLES, reference
from .prices import open_items
from .quantities import CATALOGUE
from .ranking import MEASURE, STATUS, STEPS, _cell, order_lines
from .company_criteria import MEASURES
from .reporting import label
from .value import BECAUSE, KINDS, _money, _signed, unless_text

PER_PAGE = 250
NOTHING_CHANGES = "The company decides. Nothing on this page changes a deployment."
STYLE = """
:root{color-scheme:light}
body{font:16px/1.5 system-ui,"Segoe UI",Arial,sans-serif;color:#16191d;background:#fff;max-width:60rem;margin:0 auto;padding:1.5rem 1rem 4rem}
h1{font-size:1.7rem;line-height:1.25;margin:0 0 .3rem}h2{font-size:1.2rem;margin:2.2rem 0 .5rem}h3{font-size:1rem;margin:1.2rem 0 .3rem}
p{margin:.4rem 0}ul,ol{margin:.4rem 0;padding-left:1.3rem}li{margin:.25rem 0}a{color:#0b4f8a}
.quiet{color:#555c66;font-size:.92rem}.tag{display:inline-block;border:1px solid #8a919c;border-radius:.2rem;padding:0 .45rem;margin-right:.4rem;font-size:.85rem}
.result{border:2px solid #16191d;border-radius:.3rem;padding:.9rem 1.1rem;margin:1.2rem 0}.result strong{font-size:1.25rem}
.wide{overflow-x:auto}table{border-collapse:collapse;width:100%;margin:.5rem 0;font-variant-numeric:tabular-nums}
th,td{border-bottom:1px solid #d4d8de;padding:.4rem .6rem;text-align:left;vertical-align:top}thead th{border-bottom:2px solid #16191d}
td.n,th.n{text-align:right;white-space:nowrap}tr.sum td,tr.sum th{border-top:2px solid #16191d;font-weight:600}
details{margin:.3rem 0}summary{cursor:pointer;color:#0b4f8a}code,pre{font:.88rem/1.45 Consolas,ui-monospace,monospace}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f5f7;padding:.6rem .8rem;border-radius:.2rem}
:is(td,th)>a{white-space:nowrap}article{border-top:2px solid #16191d;margin-top:2rem;padding-top:.6rem}article td{overflow-wrap:anywhere}blockquote{margin:.4rem 0;padding:.1rem .9rem;border-left:3px solid #8a919c}
:is(h2:target,:target>h2){background:#fff1b8}@media print{body{max-width:none;padding:0}a{color:inherit}details{display:none}}
"""


def _page(title, body):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{escape(title)}</title><style>{STYLE}</style></head><body>{body}</body></html>\n").encode("utf-8")


def _table(head, rows, *, numbers=(), last_is_sum=False):
    """``head`` and the cells are HTML already. ``numbers`` holds the columns to align right."""
    def cells(row, tag):
        return "".join(f'<{tag}{" class=n" if at in numbers else ""}>{cell}</{tag}>' for at, cell in enumerate(row))

    body = "".join(f'<tr{" class=sum" if last_is_sum and number == len(rows) else ""}>{cells(row, "td")}</tr>'
                   for number, row in enumerate(rows, 1))
    return f'<div class=wide><table><thead><tr>{cells(head, "th")}</tr></thead><tbody>{body}</tbody></table></div>'


def _words(value):
    """A value from the records in plain text."""
    if isinstance(value, dict):
        return "; ".join(f"{key.replace('_', ' ')}: {_words(item)}" for key, item in value.items() if item not in (None, "", []))
    if isinstance(value, (list, tuple)):
        return ", ".join(f"({_words(item)})" if isinstance(item, dict) else _words(item) for item in value)
    return {True: "yes", False: "no", None: ""}.get(value, str(value)) if value is None or isinstance(value, bool) else str(value)


def _counted(amount, unit):
    number = f"{Decimal(amount):,.2f}".rstrip("0").rstrip(".") if unit != "currency" else f"{Decimal(amount):,.2f}"
    return escape(number if unit == "currency" else f"{number} {unit}{'' if number == '1' else 's'}")


def _at_most(cost):
    """The high end of one enquiry. Where its own records are missing, its sum would look like a limit and is none."""
    return "not known" if cost.get("incomplete") else _money(cost["cost"]["high"])


def _list(items):
    return "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>" if items else ""


class Pages:
    """Everything the pages show, from the results of one run."""

    def __init__(self, analysis, data, criteria, ranking, value, causes, questions, *, state):
        self.analysis, self.data, self.criteria = analysis, data, criteria
        self.ranking, self.value, self.causes, self.questions, self.state = ranking, value, causes, questions, state
        self.names = [ranking["today"], *(name for name in (*ranking["table"], *ranking["not_ranked"]) if name != ranking["today"])]
        self.names, self.alone = list(dict.fromkeys(self.names)), ranking["status"] == "one_group"
        self.episodes = {name: [row for row in analysis["episodes"] if row["eligible"] and row["assigned_arm"] == name] for name in self.names}
        self.contacts = {row["root_enquiry_id"]: row["all_contacts"] for rows in self.episodes.values() for row in rows}
        self.root_of = {contact: root for root, contacts in self.contacts.items() for contact in contacts}
        self.page_of = {root: number // PER_PAGE + 1 for number, root in enumerate(self.contacts)}
        self.failures = defaultdict(list)
        for failure in causes["failures"]:
            self.failures[failure["enquiry_id"]].append(failure)
        self.costs = {name: {row["enquiry_id"]: row for row in value["workflows"][name]["enquiry_costs"]} if value and name in value["workflows"] else {}
                      for name in self.names}
        self.open = Counter(self.root_of.get(row["enquiry_id"], row["enquiry_id"]) for row in questions)

    # ---- words

    def say(self, text):
        """The text with the readable names of the groups."""
        for name in sorted(self.names, key=len, reverse=True):
            text = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", label(name), text)
        return escape(text)

    def link(self, enquiry):
        root = self.root_of.get(enquiry, enquiry)
        if root not in self.page_of:
            return escape(enquiry)
        return f'<a href="records/{self.page_of[root]}.html#{escape(root, quote=True)}">{escape(enquiry)}</a>'

    def links(self, enquiries, what="enquiries"):
        listed = list(enquiries)
        noun = what if len(listed) != 1 else {"enquiries": "enquiry"}.get(what, what)
        return f"<details><summary>{len(listed):,} {noun}</summary>{', '.join(map(self.link, listed))}</details>" if listed else "none"

    def group(self, name, text):
        return f'<a href="enquiries.html#{escape(name, quote=True)}">{text}</a>'

    # ---- the short page

    def index(self):
        ranking, origin = self.ranking, self.analysis["data_readiness"]
        tags = [text for text, shown in (("Synthetic data", ranking["dataset_origin"] == "synthetic"),
                                         ("Example prices, not a company's", ranking["prices"] == "illustrative"),
                                         ("No approved prices", ranking["prices"] is None)) if shown]
        count = sum(len(rows) for rows in self.episodes.values())
        head = (f"<header><h1>{'How enquiries are handled today' if self.alone else 'Which way of handling enquiries to choose'}</h1>"
                f"<p>{escape(self.criteria.company)}. {count:,} enquiries{'' if self.alone else ' compared'}, each followed for {self.analysis['analysis_config']['comparison_followup_days']} days. "
                f"Records up to {escape(str(origin['data_cutoff'])[:10])}.</p>"
                f"<p>{''.join(f'<span class=tag>{escape(tag)}</span>' for tag in tags)}</p></header>")
        return _page("Recommendation", head + "".join((
            self._result(), self._compared(), "" if self.alone else self._shown(), self._value(), self._causes(), self._to_settle(), self._limits(),
            self._decide(), self._sources())))

    def _result(self):
        ranking, first = self.ranking, self.ranking["first"]
        today = ranking["today"]
        title = (STATUS[ranking["status"]] if first is None else f"Keep today's workflow: {label(today)}" if first == today
                 else f"{label(first)} comes first")
        why = [self.say(text) for text in ranking["why"]]
        if first:
            why.append("It came first in all five runs of the AI, and every check passed.")
        for name, item in ranking["over_a_limit"].items():
            why += [self.say(f"{name} is over a limit{'.' if self.alone else ' and is not ranked.'} {broken['detail']}")
                    + (f" {self.links(broken['enquiry_ids'])}" if broken.get("enquiry_ids") else "") for broken in item["broken"]]
        why += [self.say(f"{name} is not ranked. {reason}") for name, reason in ranking["not_ranked"].items()]
        why += [self.say(f"{line}.") for line in order_lines(ranking)]
        step = STEPS[ranking["next_step"]] if ranking["next_step"] else "A person decides"
        missing = ranking["missing"].get(first, ()) if ranking["next_step"] == "continue_controlled_trial" else ()
        more = f"<p>Missing before more enquiries may go to it:</p>{_list(map(self.say, missing))}" if missing else ""
        return f"<div class=result><strong>{escape(title)}</strong>{_list(why)}<p><b>Next step:</b> {escape(step)}.</p>{more}</div>"

    def _compared(self):
        ranking = self.ranking
        names = [name for name in self.names if name in ranking["table"]]
        rows = [[escape(MEASURE[measure].name), *("" if (measure, name) == ("value", ranking["today"]) else
                                                  self.group(name, escape(_cell(measure, ranking["table"][name].get(measure)))) for name in names)]
                for measure in MEASURES if any(measure in ranking["table"][name] for name in names)]
        rows.append(["Company limits", *("over a limit" if name in ranking["over_a_limit"] else "not over a limit" for name in names)])
        rows.append(["Enquiries", *(self.group(name, f"{len(self.episodes[name]):,}") for name in names)])
        head = ["", *(escape(label(name)) + (" (today)" if name == ranking["today"] else "") for name in names)]
        return (f"<h2>{'The numbers' if self.alone else 'The ways compared'}</h2>" + _table(head, rows, numbers=range(1, len(names) + 1))
                + f"<p class=quiet>{'The saving is against today, from the worst to the best case. ' if self.value and not self.alone else ''}A rate counts the enquiries that could be checked, and the range in "
                  "brackets covers those that could not. It does not cover a wrong result, for example after the AI misread a message. "
                  "Each number opens the enquiries behind it.</p>")

    def _shown(self):
        ranking, counted = self.ranking, {reason["sentence"]: reason for reason in self.ranking["reasons"]}
        items = []
        for fact in ranking["facts"]:
            reason, text = counted.get(fact["sentence"]), self.say(fact["sentence"])
            if reason:
                priority = f" for priority {reason['priority']}" if reason["priority"] else ""
                text += f" <b>Named as a reason{priority} in {reason['runs']} of 5 runs.</b>"
            if fact["evidence"].get("enquiry_ids"):
                text += self.links(fact["evidence"]["enquiry_ids"], "enquiries with this failure")
            else:
                text += " " + self.group(fact["better"], "Enquiries")
            items.append(text)
        body = _list(items) or "<p>No difference between these options is certain in any measure.</p>"
        if ranking["against_first"] and len(ranking["places"][0]) == 1:
            body += f"<h3>What speaks against {escape(label(ranking['order'][0]))}</h3>" + _list(map(self.say, ranking["against_first"]))
        if ranking["to_judge"]:
            body += "<h3>For a person to judge, because missing records could explain it</h3>" + _list(
                self.say(f"{item['sentence']} {item['tipping_point'] or ''}".strip()) for item in ranking["to_judge"])
        if ranking["priorities"]:
            body += "<h3>Priorities of the company</h3><ol>" + "".join(
                f"<li>{escape(item['sentence'])} <span class=quiet>({escape(about)})</span></li>" for item in ranking["priorities"]
                for about in [MEASURE[item["measure"]].name.lower() if item["measure"] else "not linked to a measure"]) + "</ol>"
        rule = f"<p class=quiet>{escape(ranking['interval_rule'])}</p>" if ranking.get("interval_rule") else ""
        return "<h2>What the trial shows</h2>" + rule + body

    def _value(self):
        value = self.value
        if value is None:
            return f"<h2>What it costs</h2><p>{escape(self.state['no_value'])}</p>"
        names = list(value["workflows"])

        def cell(name, ends):
            most = "" if ends["proven"] == ends["high"] else f" to {_money(ends['high'])}"
            return self.group(name, escape(_money(ends["proven"]) + most))

        rows = [[f'{escape(line["name"])}<br><span class=quiet>{escape(line["price"])}</span>',
                 *(cell(name, value["workflows"][name]["lines"][key]["cost_per_enquiry"]) for name in names)]
                for key, line in value["workflows"][names[0]]["lines"].items()]
        rows.append(["All together", *(cell(name, value["workflows"][name]["cost_per_enquiry"]["total"]) for name in names)])
        head = ["", *(escape(label(name)) + (" (today)" if name == value["today"] else "") for name in names)]
        body = (_table(head, rows, numbers=range(1, len(names) + 1), last_is_sum=True)
                + f"<p class=quiet>{escape(value['currency'])} per enquiry: what the records prove, and at most if every open check turns out badly.</p>")
        items = []
        for name, option in value["alternatives"].items():
            if option["status"] != "valued":
                items.append(self.say(f"{name}: no value. {option['reason']}"))
                continue
            total = option["saving_per_enquiry"]["total"]
            both = (f"Saving per enquiry: {_signed(total['worst'])}" if total["worst"] == total["best"]
                    else f"Saving per enquiry, worst to best case: {_signed(total['worst'])} to {_signed(total['best'])}")
            found = {"saves": "it saves in every case that is still possible", "costs_more": "it costs more in every case that is still possible"}.get(
                option["finding"], "not settled, because " + " and ".join(BECAUSE[why] for why in option["not_settled_because"]))
            items.append(f"<b>{escape(label(name))} instead of {escape(label(value['today']))}:</b> {escape(found)}. "
                         f"{escape(both)} {escape(value['currency'])}."
                         + (f" {escape(unless_text(unless))} {self.links(unless['enquiry_ids'])}" if (unless := option.get("holds_unless")) else ""))
        for name in names:
            items += [f"{escape(label(name))}: {escape(line['group_limit'])}" for line in value["workflows"][name]["lines"].values() if "group_limit" in line]
            items += [f"{escape(label(name))}, no limit for {escape(line['name'].lower())}: {escape(line['no_high_end'])}"
                      for line in value["workflows"][name]["lines"].values() if "no_high_end" in line]
        *others, last = (text.lower() for text in KINDS.values())
        parts = f"{', '.join(others)} and {last}"
        return (f"<h2>What it costs</h2>{body}{_list(items)}<p class=quiet>{escape(parts[0].upper() + parts[1:])} are kept apart in "
                '<a href="value.json">value.json</a>. Freed staff time is money only if the company uses the time or pays for fewer hours.</p>')

    def _causes(self):
        decided = {(row["group"], row["cause"]): row["decision"] for row in self.causes["confirmations"]}
        rows, single = [], []
        for name in self.names:
            for row in (row for row in self.causes["causes"] if row["group"] == name):
                state = decided.get((name, row["cause"]), "our own check: look here first" if row["fix_in"] == "check" else "a person must confirm it")
                cells = [escape(label(name)), escape(row["name"]), f"{row['failures']:,}", escape(WHERE[row["fix_in"]]), escape(state),
                         self.links(row["enquiry_ids"])]
                (rows if row["repeats"] else single).append(cells)
        still = [row for row in self.causes["failures"] if row["group"] in self.names and not row["cause"]]
        head = ["", "Cause", "Failures", "Look in", "State", "Records"]
        body = _table(head, rows, numbers=(2,)) if rows else "<p>No cause was found more than once.</p>"
        if single:
            body += f"<details><summary>{len(single)} cause{'s' * (len(single) != 1)} seen once</summary>{_table(head, single, numbers=(2,))}</details>"
        if still:
            body += (f"<p>{len(still):,} failures have no proven cause yet.</p>"
                     + self.links(dict.fromkeys(row["enquiry_id"] for row in still), "enquiries without a cause"))
        tests = [self.say(f"{test['option']}: {test['change']}") for test in self.ranking["tests"]]
        if tests:
            body += "<h3>Proposed tests, from causes that a person confirmed</h3>" + _list(tests)
        return "<h2>Why handling failed</h2>" + body + "<p class=quiet>A cause proposes a test. A person confirms it before it supports a proposal.</p>"

    def _to_settle(self):
        items, folder = [], "THIS_FOLDER/" + self.state["folder"]
        if self.questions:
            items.append(f"<b>{len(self.questions):,} open checks.</b> Fill in the last three columns of "
                         f'<a href="{escape(self.state["folder"], quote=True)}/open_checks.csv">open_checks.csv</a>: '
                         "the answer, where you looked, and your name. A half-filled sheet can be used.")
        waiting = [row for row in self.causes["causes"] if row["repeats"] and row["fix_in"] != "check" and row["group"] in self.names
                   and not any((row["group"], row["cause"]) == (done["group"], done["cause"]) for done in self.causes["confirmations"])]
        if waiting:
            first = waiting[0]
            items.append(f"<b>{len(waiting)} cause{'s' * (len(waiting) != 1)} to confirm.</b> Read their enquiries above, then record each decision:"
                         f"<pre>python -m evaluator.causes confirm {folder}/causes.json --group {escape(first['group'])} --cause {escape(first['cause'])} "
                         '--by "your name" --reference "where your review is recorded"</pre>')
        sheet = self.state["price_sheet"]
        if sheet is not None and not sheet["approval"]:
            doubts = len(open_items(sheet))
            items.append(f"<b>Prices.</b> {f'{doubts} sentences have open questions. ' if doubts else ''}Finance answers and approves:"
                         f"<pre>python -m evaluator.prices show {folder}/prices.json</pre>")
        if not items:
            return "<h2>What people can still settle</h2><p>Nothing is open.</p>"
        return ("<h2>What people can still settle</h2>" + _list(items)
                + f"<p>Then run the same command again with <code>--reviewed {folder}</code>. Write the path of this folder for THIS_FOLDER.</p>")

    def _limits(self):
        items = [warning["detail"] for record in self.analysis["comparison_records"] for warning in record["coverage_warnings"]
                 if {record["comparator"], record["candidate"]} <= set(self.names)]
        if self.value:
            items += [f"Not priced: {CATALOGUE[key].name.lower()}. {reason}" for key, reason in self.value["not_included"].items()]
            items += self.value["notes"]
            if self.value["enquiries_left_out"]:
                items.append("Enquiries left out: " + ", ".join(
                    f"{count:,} {reason.replace('_', ' ')}" for reason, count in self.value["enquiries_left_out"].items()) + ".")
        items += [*self.state["notes"], *self.analysis["limitations"]]
        return "<h2>Limits of this result</h2>" + _list(self.say(item) for item in dict.fromkeys(items))

    def _decide(self):
        number = self.state["proposal"]
        return ("<h2>The decision</h2><p>Record what the company decides, whether it follows this page or not. The decision is stored with this exact result.</p>"
                f"<pre>python -m evaluator.decisions show {number}\npython -m evaluator.decisions choose {number} --option {escape(self.ranking['today'])} "
                f'--step {"collect_evidence" if self.alone else "continue_controlled_trial"} --by "name" --role "role" --reason "why" --reference "minutes or e-mail" --fingerprint "from show"</pre>'
                f"<p>{NOTHING_CHANGES}</p>")

    def _sources(self):
        run, reader = self.analysis["run_provenance"], self.ranking["reader"] or self.causes["reader"]
        rows = [[escape(name), escape(entry["sha256"][:16])] for name, entry in run["input_files"].items() if entry["sha256"]]
        model = ("No AI was used." if not reader else f"Hosted AI: {escape(reader['model'])}. It ran at {escape(reader['provider'])}."
                 if reader.get("provider") not in {None, "ollama"} else f"Local AI: {escape(reader['model'])}. It ran on this computer.")
        bundle = escape(self.state["bundle"], quote=True)
        details = ", ".join(f'<a href="{name}.json">{name}.json</a>' for name in ("ranking", *(("value",) if self.value else ()), "causes"))
        return (f'<h2>Where the numbers come from</h2><p>Run {escape(run["run_id"])}, with <a href="../{bundle}/analysis.json">every check</a>. '
                f'Criteria document {escape(self.state["criteria_sha256"][:16])}. {model} Details: {details}.</p>'
                f"<details><summary>Fingerprints of the {len(rows)} files</summary>{_table(['File', 'SHA-256 (start)'], rows)}</details>")

    # ---- the enquiries behind the numbers

    def enquiries(self):
        body = ['<p><a href="index.html">Back to the recommendation</a></p><h1>The enquiries behind the numbers</h1>']
        for name in self.names:
            rows, episodes = [], self.episodes[name]
            costs = self.costs[name]
            for row in episodes:
                root, state = row["root_enquiry_id"], row["outcome"]["state"]
                cost = costs.get(root)
                rows.append([self.link(root), escape(state.replace("_", " ")),
                             {True: "yes", False: "no", None: "unknown"}[row["initial_failure"]],
                             _money(row["total_cost"]) if row["total_cost"] is not None else "unknown",
                             f"{row['active_seconds'] / 60:.1f}" if row["active_seconds"] is not None else "unknown",
                             *((_money(cost["cost"]["proven"]), _at_most(cost)) if costs else ()), str(self.open[root] or "")])
            solved = Counter(row["outcome"]["state"] == "resolved" for row in episodes if row["outcome"]["state"] != "unknown")
            failed = Counter(row["initial_failure"] for row in episodes if row["initial_failure"] is not None)
            paid, minutes = [row["total_cost"] for row in episodes], [row["active_seconds"] for row in episodes]
            total = self.value["workflows"][name]["cost_per_enquiry"]["total"] if costs else None
            rows.append(["Together", *(f"{found[True]:,} of {sum(found.values()):,} known" for found in (solved, failed)),
                         f"average {_money(sum(paid) / len(paid))}" if paid and None not in paid else "unknown",
                         f"average {sum(minutes) / 60 / len(minutes):.1f}" if minutes and None not in minutes else "unknown",
                         *((f"average {_money(total['proven'])}", f"average {_money(total['high'])}") if costs else ()),
                         f"{sum(self.open[row['root_enquiry_id']] for row in episodes):,}"])
            head = ["Enquiry", "Result (solved: resolved)", "Critical failure", "Cost to run", "Staff minutes",
                    *(("Total cost, proven", "At most") if costs else ()), "Open checks"]
            body.append(f'<h2 id="{escape(name, quote=True)}">{escape(label(name))}: {len(episodes):,} enquiries</h2>'
                        + _table(head, rows, numbers=range(3, len(head)), last_is_sum=True))
        return _page("Enquiries", "".join(body))

    # ---- the records of each enquiry

    def records(self):
        """(name, content) of one page at a time, so a large export does not have to fit in memory."""
        rows = defaultdict(list)
        for table in ALL_TABLES:
            for row in self.data.tables.get(table, ()):
                if table == "ai_invoice":  # cited by month, item, currency and tariff
                    parts = [str(row.get(key) or "") for key in ("period", "line_item", "currency")]
                    rows["ai_invoice.csv#" + "/".join([*parts, *filter(None, [tariff_key(row)])])].append(row)
                elif table != "messages":
                    rows[reference(table, row)].append(row)
        for name, amount in (self.data.cost_parameters or {}).items():
            rows[f"cost_parameters.json#{name}"].append({name: amount})
        checked = {row["enquiry_id"]: row for row in self.analysis["enquiries"]}
        for row in (self.analysis.get("person_findings") or {}).get("answers", ()):
            rows[f"findings#{row['question_id']}"].append(row)
        group_of = {row["root_enquiry_id"]: name for name, episodes in self.episodes.items() for row in episodes}
        pages = defaultdict(list)
        for root, number in self.page_of.items():
            pages[number].append(root)
        for number, roots in pages.items():
            body = ['<p><a href="../index.html">Back to the recommendation</a></p><h1>Records of the enquiries</h1>']
            body += [self._record(root, group_of[root], checked, rows) for root in roots]
            yield f"records/{number}.html", _page("Records", "".join(body))

    def _record(self, root, group, checked, rows):
        body, refs = [f'<article id="{escape(root, quote=True)}"><h2>{escape(root)}</h2><p>{escape(label(group))}</p>'], []
        for failure in self.failures[root]:
            refs += failure["refs"]
            body.append(f"<p><b>Failure ({escape(failure['kind'].replace('_', ' '))}).</b> {escape(failure['why'])}</p>")
        for contact in self.contacts[root]:
            result = checked[contact]
            details, checks = result.get("checkpoint_result") or result, []
            events = [[escape(event["at"][:16].replace("T", " ")), escape(event["event"]), escape(_words(event["detail"]))]
                      for event in result.get("timeline") or ()]
            for reply in (details.get("verification") or {}).get("replies", ()):
                checks += self._checks(reply["response_id"], reply["criteria"], refs)
            others = {name: check for name, check in (details.get("criteria") or {}).items() if "escalation" in name or "follow_up" in name}
            checks += self._checks(contact, others, refs)
            refs += (details.get("outcome") or {}).get("refs") or []
            body.append(f"<h3>{escape(contact)}</h3>" + _table(["Time (UTC)", "What happened", ""], events)
                        + (_table(["Checked", "Check", "Result", "Why"], checks) if checks else ""))
        if cost := self.costs[group].get(root):
            lines = self.value["workflows"][group]["lines"]
            priced = [[escape(lines[key]["name"]), _counted(line["proven"], lines[key]["unit"]), _counted(line["high"], lines[key]["unit"]),
                       escape(lines[key]["price"])] for key, line in cost["lines"].items()]
            refs += [ref for line in cost["lines"].values() for ref in line["refs"]]
            names = [lines[key]["name"].lower() for key in cost.get("incomplete", ())]
            limit = f"Its records of {' and '.join(names)} are incomplete, so there is no upper limit." if names else ""
            body.append(f"<h3>Cost</h3><p>{_money(cost['cost']['proven'])} {escape(self.value['currency'])} proven, "
                        f"{'and more is possible' if names else 'at most ' + _money(cost['cost']['high'])}. {escape(limit)}</p>"
                        + _table(["Counted", "Proven", "At most", "Price"], priced, numbers=(1, 2)))
        used = [[escape(ref.replace("findings#", "Answer of a person, ")), escape(_words(row))] for ref in dict.fromkeys(refs) for row in rows.get(ref, ())]
        return "".join(body) + f"<details><summary>{len(used)} records used</summary>{_table(['Record', 'Content'], used)}</details></article>"

    def _checks(self, about, criteria, refs):
        rows = []
        for name, check in criteria.items():
            if check["status"] != "not_applicable":
                refs += check.get("refs") or []
                hours = check.get("eta_error_seconds")
                why = check.get("reason") or (f"{hours / 3600:+.1f} hours" if hours else "")
                rows.append([escape(about), escape(name.replace("_", " ")), escape(check["status"]), escape(why)])
        return rows
