from app.importer.suggest import suggest_mapping

APOLLO = ["First Name", "Last Name", "Title", "Company Name", "Company Name for Emails", "Email",
          "Email Status", "Seniority", "Website", "Person Linkedin Url", "Company Linkedin Url",
          "Country", "Industry", "Corporate Phone", "Work Direct Phone"]


def test_apollo_style_headers():
    m = suggest_mapping(APOLLO, {})
    assert m["email"].header == "Email"
    assert m["first_name"].header == "First Name"
    assert m["job_title"].header == "Title"
    assert m["company_name"].header == "Company Name"
    assert m["website"].header == "Website"
    assert m["linkedin_url"].header == "Person Linkedin Url"
    assert m["email_status"].header == "Email Status"
    assert m["phone"].header == "Work Direct Phone"


def test_values_identify_oddly_named_columns():
    samples = {
        "Mail": ["a@x.com", "b@y.com", "c@z.com"],
        "Site": ["acme.com", "www.beta.net", "https://gamma.io"],
        "Notes": ["call back", "left voicemail", "interested"],
    }
    m = suggest_mapping(["Contact", "Mail", "Site", "Notes"], samples)
    assert m["email"].header == "Mail"
    assert m["website"].header == "Site"