import analyzer
from ai_providers import estimate_tokens, parse_json_object

TENDER = analyzer.pages_from_text(
    "ELIGIBILITY CRITERIA\n"
    "The bidder shall have a minimum average annual\n"
    "turnover of Rs. 5,00,00,000/- (Rupees Five Crore)\n"
    "during the last three financial years.\n"
    "EMD: 50000\n"
    "Bidders shall not be blacklisted by any Government body."
)


def found(quote):
    return analyzer.find_citation(quote, TENDER)["found"]


def test_real_quotes_are_found_across_lines():
    citation = analyzer.find_citation(
        "minimum average annual turnover of Rs. 5,00,00,000/- (Rupees Five Crore) during", TENDER)
    assert (citation["found"], citation["line"], citation["section"]) == (True, 2, "ELIGIBILITY CRITERIA")
    assert found("EMD: 50000")


def test_invented_or_altered_quotes_are_not_confirmed():
    assert not found("The bidder shall have a minimum average annual turnover of Rs 10 lakh only")
    assert not found("turnover of Rs. 50,00,00,000/- (Rupees Five Crore) during the last three")
    assert not found("Bidders shall be blacklisted by any Government body")
    assert not found("EMD: 5000")


def test_stored_pdf_text_keeps_pages_and_lines():
    pages = [analyzer._make_page(1, "Title\n\nLine three"), analyzer._make_page(3, "Another page")]
    back = analyzer.pages_from_stored(analyzer.pages_to_text(pages))
    assert [(p["page"], p["lines"]) for p in back] == [(p["page"], p["lines"]) for p in pages]


def test_long_tender_keeps_the_deciding_clause_within_budget():
    filler = "\n".join(f"{i}. The site must be kept tidy." for i in range(200))
    pages = [analyzer._make_page(n, filler) for n in range(1, 41)]
    pages[29] = analyzer._make_page(30, filler + "\nMinimum annual turnover required\nRs 7 Crore")
    text, info = analyzer.select_for_prompt(pages, 1500)
    assert "Rs 7 Crore" in text and 30 in info["pages_used"] and not info["complete"]
    assert estimate_tokens(text) <= 1530


def test_numbers_cost_more_tokens_than_prose():
    assert estimate_tokens("12,34,567 89,01,234 " * 50) > estimate_tokens("the bidder shall " * 59) * 2


def decide(*statuses, ai_decision="Bid"):
    report = analyzer.normalize_report({
        "bid_decision": {"decision": ai_decision},
        "eligibility_match": [{"criterion": f"c{i}", "status": s} for i, s in enumerate(statuses)],
    })
    return analyzer.compute_scores(report)["bid_decision"]["decision"]


def test_unverified_is_not_treated_as_failed():
    assert decide(*["NEEDS_VERIFICATION"] * 4, ai_decision="Do Not Bid") == "Need More Information"
    assert decide(*["PARTIAL"] * 3) == "Bid with Caution"
    assert decide("PASS", "PASS") == "Bid"
    assert decide("FAIL", "PASS", "PASS") == "Bid with Caution"
    assert decide("FAIL", "FAIL", "PASS") == "Do Not Bid"


def test_messy_model_output_is_tolerated():
    report = analyzer.compute_scores(analyzer.normalize_report({
        "financial_requirements": None, "technical_fit": "n/a", "recommendations": "Bid early",
        "eligibility_match": "Turnover must be 5 crore", "scores": "85%",
    }))
    assert report["recommendations"] == ["Bid early"]
    assert report["eligibility_match"][0]["status"] == "NEEDS_VERIFICATION"
    assert parse_json_object('Sure:\n```json\n{"a": 1}\n``` {done}') == {"a": 1}
