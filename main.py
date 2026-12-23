import os
import re
import time
import json
import sqlite3
import pandas as pd
import requests
from google import genai
from google.genai import types
from jobspy import scrape_jobs

from sources import fetch_direct_jobs

CONFIG = {
    # Scraper Settings
    "search_terms": "internship software",
    "location": "Cluj-Napoca, Romania",
    "indeed_country": "romania",
    "platforms": ["linkedin", "indeed"],
    "max_results": 15,
    "city": "Cluj-Napoca",
    "smartrecruiters_companies": ["BoschGroup", "Endava", "ACCESA", "Frequentis"],
    "repost_days": 60,
    
    "candidate_profiles": {
        "Serban": """
        - Education: Second-year Artificial Intelligence student at Babeș-Bolyai University. Informatics olympiad award winner.
        - Languages: Python, C, C++, JavaScript, Luau, Bash, ASM, Java.
        - Software Engineering & Architecture: Backend API development (FastAPI, REST), Data Engineering (ETL, pandas, SQLite, Web Scraping), Infrastructure (Docker, Linux, Git), and Game Development (client-server networks, custom physics, Roblox Knit framework).
        - AI & Machine Learning: Generative AI workflows, Large Language Models (Gemini, Ollama), NLP, Vector Databases (ChromaDB), RAG pipelines, and Semantic Search algorithms.
        - Spatial & Algorithms: Live GTFS real-time integration, OSRM dynamic routing, NetworkX graph algorithms, 1D projection mathematics, and Web GIS map rendering (Leaflet.js).
        - Notable Projects: 'ClujPulse' (Real-time public transit map visualizer using FastAPI & Docker), 'GitRecall' (Local AI-powered CLI Git assistant), 'Internship Scraper' (Automated NLP job evaluator pipeline), 'CADPilot' (AI 3D model generator, Top 80 InnovationLabs), and 'OverEngineered' (Multiplayer party game, Project Lead managing a team of 8).
        """,
        "Alexia": """
        - Education: Second-year Artificial Intelligence student at Babeș-Bolyai University.
        - Experience: No professional experience yet; looking for a first internship.
        - Languages: Python, C, C++, Bash, ASM, Java.
        - Core Engineering: Algorithms and optimization (metaheuristics: ant colony, genetic algorithms, simulated annealing, tabu search, hill climbing with 2-opt), data structures, lossless compression and bit-level file formats, CLI tools, Pygame visualization.
        - Notable Projects: 'TSP' (interactive Traveling Salesperson solver on the Berlin52 benchmark with five metaheuristics and real-time route visualization) and 'Huffman_Encoder_Decoder' (C++ Huffman file compressor/decompressor with custom file header and tree serialization).
        """,
    },
    
    "webhook_delay": 2.0,
    "snippet_max_length": 350
}

class JobDatabase:
    def __init__(self, db_name='internships.db'):
        self.conn = sqlite3.connect(db_name)
        self.cursor = self.conn.cursor()
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS posted_jobs (
                job_url TEXT PRIMARY KEY,
                date_found TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS posted_titles (
                job_key TEXT PRIMARY KEY,
                date_posted TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        self.conn.commit()

    @staticmethod
    def _job_key(title, company):
        if pd.isna(title) or pd.isna(company):
            return None
        title_words = re.findall(r"\w+", str(title).lower())
        company_words = [w for w in re.findall(r"\w+", str(company).lower()) if w not in ("robert", "sc", "the")]
        if not title_words or not company_words:
            return None
        return f"{' '.join(title_words)}|{company_words[0]}"

    def job_exists(self, job_url: str) -> bool:
        self.cursor.execute("SELECT 1 FROM posted_jobs WHERE job_url = ?", (job_url,))
        return self.cursor.fetchone() is not None

    def known_urls(self) -> set:
        return {row[0] for row in self.cursor.execute("SELECT job_url FROM posted_jobs")}

    def is_repost(self, title, company) -> bool:
        self.cursor.execute(
            "SELECT 1 FROM posted_titles WHERE job_key = ? AND date_posted >= datetime('now', ?)",
            (self._job_key(title, company), f"-{CONFIG['repost_days']} days")
        )
        return self.cursor.fetchone() is not None

    def mark_url_seen(self, job_url: str):
        self.cursor.execute("INSERT OR IGNORE INTO posted_jobs (job_url) VALUES (?)", (job_url,))
        self.conn.commit()

    def mark_job_posted(self, job_url: str, title, company):
        self.mark_url_seen(job_url)
        key = self._job_key(title, company)
        if key:
            self.cursor.execute("INSERT OR REPLACE INTO posted_titles (job_key) VALUES (?)", (key,))
            self.conn.commit()

class AIEvaluator:
    def __init__(self, api_key: str):
        self.client = genai.Client(api_key=api_key)
        self.model_name = 'gemini-3.6-flash'

    def evaluate_fit(self, title: str, description: str) -> dict:
        profiles = CONFIG['candidate_profiles']
        profiles_text = "\n".join(f'Candidate "{name}":\n{text}' for name, text in profiles.items())
        prompt = f"""
        You are an expert technical recruiter evaluating an internship opportunity for several candidates.
        Evaluate each candidate independently.
        
        {profiles_text}
        
        Job Title: {title}
        Job Description: {description}
        
        Return a JSON object whose keys are exactly the candidate names ({", ".join(f'"{n}"' for n in profiles)}).
        Each value is an object with exactly two keys:
        - "score": An integer from 1 to 10 representing how well that candidate's skills and level match the job.
        - "reason": A single, concise sentence explaining the score based on that candidate's specific background.
        """
        
        for attempt in range(3):
            try:
                chat = self.client.chats.create(model=self.model_name)
                response = chat.send_message(
                    prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json")
                )

                if not response.text:
                    return self._fallback("No response from AI model.")
                
                result = json.loads(response.text)
                if not isinstance(result, dict):
                    return self._fallback("Invalid JSON format.")
                return {
                    name: result[name] if isinstance(result.get(name), dict)
                    else {"score": 0, "reason": "Missing from AI response."}
                    for name in profiles
                }
                
            except Exception as e:
                error_msg = str(e)
                if "503" in error_msg or "429" in error_msg:
                    sleep_time = 5 * (2 ** attempt) 
                    print(f"Gemini servers busy. Retrying in {sleep_time}s...")
                    time.sleep(sleep_time)
                else:
                    print(f"Gemini Error: {e}")
                    return self._fallback("Could not generate AI score due to API error.")

        return self._fallback("Evaluation failed after retries.")

    @staticmethod
    def _fallback(reason: str) -> dict:
        return {name: {"score": 0, "reason": reason} for name in CONFIG['candidate_profiles']}

class DiscordWebhook:
    def __init__(self, webhook_url: str):
        self.url = webhook_url

    def _get_color_for_score(self, score: int) -> int:
        """
        Returns a Discord hex color based on the match score.
        """

        if score >= 8: return 0x2ecc71
        if score >= 5: return 0xf1c40f
        return 0xe74c3c

    def _clean_val(self, val, default="Unknown"):
        return default if pd.isna(val) or not val else str(val)

    @staticmethod
    def _format_posted_date(val) -> str:
        date = pd.to_datetime(val, errors='coerce', utc=True)
        if pd.isna(date):
            return "Unknown"
        return f"{date.strftime('%d %b %Y')} (<t:{int(date.timestamp())}:R>)"

    @staticmethod
    def _score(evaluation: dict) -> int:
        try:
            return int(evaluation.get('score', 0))
        except (TypeError, ValueError):
            return 0

    def send_job_alert(self, job_row: pd.Series, ai_evals: dict) -> bool:
        title = self._clean_val(job_row.get('title'), 'Unknown Title')
        job_url = str(job_row.get('job_url'))
        desc = self._clean_val(job_row.get('description'), 'No description available.')
        
        scores = {name: self._score(ev) for name, ev in ai_evals.items()}
        color = self._get_color_for_score(max(scores.values(), default=0))
        score_tag = " | ".join(f"{name} {score}/10" for name, score in scores.items())
        analysis = "\n".join(
            f"**{name} ({scores[name]}/10):** {ev.get('reason', 'N/A')}" for name, ev in ai_evals.items()
        )
        
        if len(desc) > CONFIG['snippet_max_length']:
            desc = desc[:CONFIG['snippet_max_length']].rsplit(' ', 1)[0] + "..."

        posted = self._format_posted_date(job_row.get('date_posted'))

        payload = {
            "embeds": [{
                "title": f"[{score_tag}] {title}"[:256],
                "url": job_url,
                "description": f"**AI Analysis:**\n{analysis}\n\n**Snippet:**\n{desc}",
                "color": color,
                "fields": [
                    {"name": "Company", "value": self._clean_val(job_row.get('company'), 'Unknown'), "inline": True},
                    {"name": "Location", "value": self._clean_val(job_row.get('location'), 'Unknown'), "inline": True},
                    {"name": "Posted", "value": posted, "inline": True}
                ],
                "footer": {"text": f"Source: {self._clean_val(job_row.get('site'), 'Unknown').capitalize()}"}
            }]
        }
        
        response = requests.post(self.url, json=payload)
        if response.status_code == 204:
            return True
        else:
            print(f"Webhook Failed: {response.status_code} - {response.text}")
            return False

def run_scraper():
    WEBHOOK_URL = os.getenv('DISCORD_WEBHOOK_URL')
    GEMINI_KEY = os.getenv('GEMINI_API_KEY')

    if not WEBHOOK_URL or not GEMINI_KEY:
        raise ValueError("CRITICAL ERROR: Missing DISCORD_WEBHOOK_URL or GEMINI_API_KEY environment variables!")

    db = JobDatabase()
    ai = AIEvaluator(api_key=GEMINI_KEY)
    discord = DiscordWebhook(webhook_url=WEBHOOK_URL)

    print(f"Searching for '{CONFIG['search_terms']}' in {CONFIG['location']}...")
    try:
        jobs = scrape_jobs(
            site_name=CONFIG['platforms'],
            search_term=CONFIG['search_terms'],
            location=CONFIG['location'],
            results_wanted=CONFIG['max_results'],
            country_indeed=CONFIG['indeed_country'],
            fetch_description=True
        )
    except Exception as e:
        print(f"Scraper error: {e}")
        jobs = pd.DataFrame()

    print("Checking company websites and local job boards...")
    listings = jobs.to_dict('records') + fetch_direct_jobs(
        CONFIG['city'], CONFIG['smartrecruiters_companies'], db.known_urls().__contains__
    )

    if not listings:
        print("No jobs found this run.")
        return

    print(f"Found {len(listings)} jobs. Checking against database...")
    
    new_jobs_count = 0
    for row in listings:
        job_url = row.get('job_url')
        if pd.isna(job_url) or not job_url:
            continue
            
        if db.job_exists(job_url):
            continue

        if db.is_repost(row.get('title'), row.get('company')):
            db.mark_url_seen(job_url)
            continue
            
        new_jobs_count += 1
        title = row.get('title', 'Unknown')
        print(f"\nProcessing new job: {title}")
        
        description = row.get('description')
        if pd.isna(description) or not description:
            description = "Not available. Evaluate from the job title only."
        ai_evals = ai.evaluate_fit(title, str(description))
        
        if discord.send_job_alert(row, ai_evals):
            db.mark_job_posted(job_url, row.get('title'), row.get('company'))
            scores = ", ".join(f"{name}: {ev.get('score', 0)}" for name, ev in ai_evals.items())
            print(f"Sent to Discord (Scores: {scores})")
            
            time.sleep(CONFIG['webhook_delay'])
            
    print(f"\nFinished! Processed {new_jobs_count} new postings.")

if __name__ == "__main__":
    run_scraper()
