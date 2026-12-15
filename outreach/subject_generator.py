def make_subject(role_title: str, name: str, company: str = "") -> str:
    parts = [role_title, f"at {company}" if company and company != "Unknown company" else "", name]
    return " - ".join(part for part in parts if part).strip(" -")
