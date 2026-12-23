import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; InternshipScraper/1.0)"}
TIMEOUT = 20

EARLY_CAREER = re.compile(
    r"\b(interns?|internships?|students?|juniors?|jr|trainees?|graduates?|entry[- ]level|stagiu|stagiar[ai]?)\b",
    re.IGNORECASE
)
EARLY_LEVELS = {"internship", "entry_level"}


def _get(url: str, **params) -> requests.Response:
    response = requests.get(url, params=params or None, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response


def _text(html: str) -> str:
    return BeautifulSoup(html or "", "html.parser").get_text("\n", strip=True)


def _is_early_career(title: str) -> bool:
    return bool(EARLY_CAREER.search(title))


def fetch_smartrecruiters(company_id: str, city: str, is_known) -> list:
    base = f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings"
    items = []
    while True:
        page = _get(base, country="ro", limit=100, offset=len(items)).json()
        items.extend(page["content"])
        if not page["content"] or len(items) >= page["totalFound"]:
            break

    jobs = []
    for item in items:
        place = item["location"]
        place_name = (place.get("city") or "").lower()
        if city.lower() not in place_name and "remote" not in place_name and not place.get("remote"):
            continue
        level = (item.get("experienceLevel") or {}).get("id")
        if not _is_early_career(item["name"]) and level not in EARLY_LEVELS:
            continue
        url = f"https://jobs.smartrecruiters.com/{company_id}/{item['id']}"
        if is_known(url):
            continue
        sections = _get(f"{base}/{item['id']}").json()["jobAd"]["sections"]
        parts = [
            _text((sections.get(key) or {}).get("text"))
            for key in ("jobDescription", "qualifications", "additionalInformation")
        ]
        jobs.append({
            "site": "company website",
            "title": item["name"],
            "company": item["company"]["name"],
            "location": place.get("fullLocation") or city,
            "job_url": url,
            "date_posted": item.get("releasedDate"),
            "description": "\n".join(part for part in parts if part)
        })
    return jobs


def fetch_hipo(city: str, is_known) -> list:
    base = "https://www.hipo.ro"
    page = _get(
        f"{base}/locuri-de-munca/cautajobfiltre/IT-Software,IT-Hardware/{city}/Student--Absolvent,0-1-an-experienta/"
    )
    soup = BeautifulSoup(page.text, "html.parser")
    jobs = []
    seen = set()
    for link in soup.select('a[href*="/locuri-de-munca/locuri_de_munca/"]'):
        title = link.get_text(" ", strip=True)
        url = urljoin(base, link["href"])
        if not _is_early_career(title) or url in seen or is_known(url):
            continue
        seen.add(url)
        detail = BeautifulSoup(_get(url).text, "html.parser").select_one("#anunt-content")
        jobs.append({
            "site": "hipo.ro",
            "title": title,
            "company": url.split("/locuri_de_munca/")[1].split("/")[1].replace("-", " "),
            "location": city,
            "job_url": url,
            "date_posted": None,
            "description": detail.get_text("\n", strip=True) if detail else None
        })
    return jobs


def fetch_juniors(city: str, is_known) -> list:
    soup = BeautifulSoup(_get("https://juniors.ro/jobs").text, "html.parser")
    jobs = []
    for card in soup.select("li.job"):
        link = card.select_one("a.btn-url")
        place = card.select_one(".job_header_title strong")
        if not link or not place or "cluj" not in place.get_text().lower() or is_known(link["href"]):
            continue
        details = {}
        for row in card.select(".job_requirements li"):
            label, _, value = row.get_text(" ", strip=True).partition(":")
            details[label.strip()] = value.strip()
        tags = ", ".join(tag.get_text(strip=True) for tag in card.select(".job_tags li"))
        jobs.append({
            "site": "juniors.ro",
            "title": card.h3.get_text(" ", strip=True),
            "company": details.get("Companie"),
            "location": city,
            "job_url": link["href"],
            "date_posted": None,
            "description": f"Technologies: {tags}. Experience: {details.get('Experiență solicitată', 'Not specified')}."
        })
    return jobs


def fetch_direct_jobs(city: str, company_ids: list, is_known) -> list:
    tasks = {}
    for company_id in company_ids:
        tasks[company_id] = (fetch_smartrecruiters, company_id, city)
    tasks["hipo.ro"] = (fetch_hipo, city)
    tasks["juniors.ro"] = (fetch_juniors, city)

    jobs = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {name: pool.submit(task[0], *task[1:], is_known) for name, task in tasks.items()}
        for name, future in futures.items():
            try:
                found = future.result()
                print(f"{name}: {len(found)} new early-career jobs")
                jobs.extend(found)
            except Exception as e:
                print(f"{name} failed: {e}")
    return jobs
