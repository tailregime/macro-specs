"""Extract uncommenced commitments from issuer-specific SEC filing contexts."""

from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from xml.etree import ElementTree as ET

from ai_capex_credit.sources import LOCAL, fetch_one, write_bytes

ARCHIVE = "https://www.sec.gov/Archives/edgar/data"
FILENAMES = {789019: "msft", 1652044: "goog", 1326801: "meta", 1018724: "amzn", 1341439: "orcl"}
XBRL = {"x": "http://www.xbrl.org/2003/instance", "d": "http://xbrl.org/2006/xbrldi"}
OBLIGATION = "UnrecordedUnconditionalPurchaseObligationBalanceSheetAmount"
OPERATING = "OperatingLeaseLeaseNotYetCommencedMember"
FINANCE = "FinancingLeaseLeaseNotYetCommencedMember"
COMBINED = "OperatingAndFinanceLeasesLeaseNotYetCommencedMember"


def filing_location(cik, row):
    accession = row["accession"].replace("-", "")
    if len(accession) != 18 or not accession.isascii() or not accession.isdecimal():
        raise ValueError("invalid EDGAR accession")
    leaf = f"{FILENAMES[cik]}-{row['end'].replace('-', '')}"
    return LOCAL / f"lease-{accession}.xml", f"{ARCHIVE}/{cik}/{accession}/{leaf}"


def fetch_lease(cik, row):
    path, url = filing_location(cik, row)
    if not path.exists():
        try:
            payload = fetch_one(url + "_htm.xml", ET.fromstring)
            write_bytes(path, payload)
        except (OSError, HTTPException, ET.ParseError, ValueError) as exc:
            return str(exc)
    return None


def lease_notes(cik, row):
    path, url = filing_location(cik, row)
    if not path.exists():
        return {}
    root = ET.parse(path).getroot()
    fields = {
        "operating": "uncommenced_operating_usd",
        "finance": "uncommenced_finance_usd",
        "combined": "uncommenced_lease_usd",
    }
    valid_contexts = {}
    for context in root.findall("x:context", XBRL):
        if context.findtext("x:period/x:instant", namespaces=XBRL) != row["end"]:
            continue
        identity = context.findtext("x:entity/x:identifier", namespaces=XBRL)
        if identity is None or not identity.isdecimal() or int(identity) != cik:
            continue
        members = [member.text.split(":")[-1] for member in context.findall(".//d:explicitMember", XBRL)]
        valid_contexts[context.get("id")] = members
    usd_units = {unit.get("id") for unit in root.findall("x:unit", XBRL)
                 if unit.findtext("x:measure", "", XBRL).split(":")[-1] == "USD"}
    facts = {field: set() for field in fields.values()}
    for node in root:
        members = valid_contexts.get(node.get("contextRef"))
        if members is None or node.get("unitRef") not in usd_units:
            continue
        tag = node.tag.split("}")[-1]
        bucket = uncommenced_bucket(cik, row["accession"], tag, members)
        if bucket:
            try:
                amount = Decimal(node.text)
                if amount.is_finite() and amount == int(amount) and amount >= 0:
                    facts[fields[bucket]].add(int(amount))
            except (InvalidOperation, TypeError):
                continue
    extracted = {key: next(iter(values)) for key, values in facts.items() if len(values) == 1}
    if all(fields[key] in extracted for key in ("operating", "finance")) and fields["combined"] not in extracted:
        extracted[fields["combined"]] = extracted[fields["operating"]] + extracted[fields["finance"]]
    if extracted:
        extracted["lease_note_source"] = url + ".htm"
    return extracted


def uncommenced_bucket(cik, accession, tag, members):
    if tag == OBLIGATION:
        if cik == 789019 and accession == "0001193125-26-436133" and members in [
            ["OperatingLeaseMember"], ["FinanceLeaseMember"],
        ]:
            # The filing tags the same combined total under two members.
            return "combined"
        if cik == 1652044 and accession == "0001652044-26-000084" and members == [OPERATING]:
            # The note describes the amount as the total for leases not yet commenced.
            return "combined"
        match = {(OPERATING,): "operating", (FINANCE,): "finance", (COMBINED,): "combined"}.get(tuple(members))
        if match:
            return match
        # Meta's named 10-Q tags the lease-note total without a dimension.
        if cik == 1326801 and accession == "0001628280-26-066773" and not members:
            return "combined"
    if not members and tag == "LesseeOperatingLeaseLeaseNotYetCommencedLeaseCommitments" and cik == 1341439:
        # Oracle describes the extension amount as additional leases in the note.
        return "combined"
    return None
