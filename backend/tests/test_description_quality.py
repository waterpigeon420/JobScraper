from app.services.verification_service import description_quality_issues, extract_visible_text


def test_description_quality_flags_short_truncated_text() -> None:
    issues = description_quality_issues("Azure Python Databricks,")

    assert "very_short" in issues
    assert "suspicious_ending" in issues


def test_description_quality_accepts_long_natural_text() -> None:
    issues = description_quality_issues(("Build and operate reliable Python services. " * 40).strip())

    assert issues == []


def test_extract_visible_text_ignores_script_and_style() -> None:
    text = extract_visible_text(
        "<html><style>hidden</style><body><h1>Backend Engineer</h1>"
        "<script>ignored()</script><p>Build APIs.</p></body></html>"
    )

    assert text == "Backend Engineer Build APIs."
