"""LinkedIn module: find relevant jobs and apply (Easy Apply, or the employer's own site). READ-ONLY on the user's profile.

Everything here is best-effort against a site we cannot test offline: selectors live in selectors.py (override them in
config/selectors.linkedin.override.yaml without touching code) and every click goes through guard.py, which refuses anything that
would change the user's LinkedIn profile or contact other people.
"""
