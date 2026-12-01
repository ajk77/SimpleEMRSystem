# Simple EMR System

Version 2024.2.

Simple EMR System is a local electronic medical record interface for laboratory studies of EMR design and usability. A participant signs in and opens assigned cases. An admin signs in to configure studies, users, cases, and steps.

This file is the local install and first-run guide.

## Prerequisites

Python 3.10 or newer. The install scripts and the Docker image use Python 3.12. `requirements.txt` installs Django 5.2 LTS.

The install downloads the chart scripts, so that step needs network access.

## Passwords for the first run

Settings read the process environment. `.env.example` lists the variable names. Export the ones below in the same shell you use for the install scripts, `load_resources`, `bootstrap_admin`, and `runserver`.

```bash
export SEMR_ADMIN_USERNAME='admin'
export SEMR_ADMIN_PASSWORD='replace-with-a-password'
export SEMR_PARTICIPANT_PASSWORD='replace-with-a-password'
```

On Windows `cmd`:

```bat
set SEMR_ADMIN_USERNAME=admin
set SEMR_ADMIN_PASSWORD=replace-with-a-password
set SEMR_PARTICIPANT_PASSWORD=replace-with-a-password
```

`python manage.py bootstrap_admin` reads `SEMR_ADMIN_USERNAME` and `SEMR_ADMIN_PASSWORD` from the environment and creates a staff admin. Run it after `migrate`. If either variable is missing, the command prints:

```text
SEMR_ADMIN_USERNAME and SEMR_ADMIN_PASSWORD are not both set. No admin account was created.
```

Running it again for an admin who already exists leaves that password as it is. A username that already belongs to a participant is left unchanged.

`python manage.py load_resources` applies `SEMR_PARTICIPANT_PASSWORD` when it creates a participant. Set that variable before the first import, including before `install.sh` or `install.bat`. A later import leaves an existing password as it is. If the variable is unset when the account is created, the account is stored with an unusable password. Sign in as admin and set a password on that user's configuration page.

Passwords are stored as Django hashes in SQLite. `user_details.json` holds the user id and the case assignments.

## Install

Run this from the project root, with the variables above exported.

### Linux and macOS

```bash
chmod +x install.sh
./install.sh
```

### Windows

```bat
install.bat
```

Each script creates a `semr_env` virtual environment, installs `requirements.txt`, downloads the chart scripts, runs `migrate`, `load_resources`, and `bootstrap_admin`, then starts `runserver` in the foreground. Stop the server with Ctrl+C.

### Manual install

```bash
python3 -m venv semr_env
source semr_env/bin/activate
python -m pip install -r requirements.txt
python tools/fetch_frontend.py
python manage.py migrate
python manage.py load_resources
python manage.py bootstrap_admin
python manage.py runserver
```

On Windows, activate with `semr_env\Scripts\activate`.

`python tools/fetch_frontend.py` saves these files under `SEMRinterface/static/js/`:

- `jquery-3.6.4.min.js`
- `highstock-8.2.2.js`
- `bootstrap.min.js`

They are gitignored. The chart page loads them from that directory. Highcharts 8.2.2 is commercial software. A license is still required for use beyond evaluation.

`python manage.py migrate` creates `db.sqlite3` in the project root. That SQLite file is the database for this install.

`python manage.py load_resources` imports users, assignments, steps, and existing result lines from each `resources/*_study` directory. `python manage.py load_resources --reset` deletes those imported studies and loads them again. Admin accounts stay.

`python manage.py runserver` serves http://127.0.0.1:8000/SEMRinterface/ . The `resources/` directory is the one next to `manage.py`, so studies are found when the server is started from another working directory.

`setup_wizard.py` is deprecated. It rewrites `SEMRproject/settings.py`. Use the environment variables above.

## Sign in

### Admin, first time

When `bootstrap_admin` prints `Created admin account …`, open:

http://127.0.0.1:8000/SEMRinterface/config/login/

Sign in with `SEMR_ADMIN_USERNAME` and `SEMR_ADMIN_PASSWORD`. Configuration is at http://127.0.0.1:8000/SEMRinterface/config/ and lists the imported studies. Open a study for its users, cases, and results.

On a user page you can create a participant, set a password, retire or restore the account, and assign a case that already has a step list. On a case's steps page you can set each step's time range in Unix milliseconds, its kind (`familiar` or `select`), the opening zoom, and the hour band. Opening zoom defaults to 2.5 days. The hour band defaults to 24 hours. The next time a participant opens the case, the chart uses the saved steps.

Results for a study are at `/SEMRinterface/config/<study_id>/results/`. **Export JSON lines** downloads one JSON object per line, with `user_id`, `case_id`, `time_step`, and `selected_ids`.

Study configuration is this set of pages. Django's site at `/admin/` is separate.

A signed-in admin who opens `/SEMRinterface/` lands on the configuration home.

### Participant

Open:

http://127.0.0.1:8000/SEMRinterface/login/

Choose the study, enter the user id, and enter the participant password. The participant then sees their assigned cases.

Sample accounts imported from `user_details.json`:

| Study | User ids |
| --- | --- |
| `demo_study` | `testUser1`, `testUser2` |
| `synthea_study` | `demo_234`, `demo2` |

`testUser1` in `demo_study` is assigned case `10000101`. That case imports two steps: familiar, then select.

An anonymous visit to http://127.0.0.1:8000/SEMRinterface/ goes to the participant login. A signed-in participant lands on their case list. Each login page links to the other.

## Chart JSON stays on disk

Accounts, assignments, steps, and selections live in `db.sqlite3`. The chart reads these files from disk on each case open, under `resources/<study_id>/`:

- `data_layout.json`
- `variable_details.json`
- `med_details.json`
- `cases_all/<case_id>/demographics.json`
- `cases_all/<case_id>/observations.json`
- `cases_all/<case_id>/medications.json`
- `cases_all/<case_id>/note_panel_data.json`

`load_resources` leaves those files in place. On the first import of a study it copies existing lines from `stored_results.txt` into SQLite. Later selections are saved in SQLite. Export them from the study's results page.

## MIMIC-IV

The chart does not read MIMIC tables. `tools/import_mimic.py` writes one folder per `icu.icustays` stay under a `resources/*_study` directory, in the same JSON shape as `demo_study`. It does not download data. Point `--mimic-dir` at a local extract with `hosp/`, `icu/`, and optionally `note/` (plain `.csv` or `.csv.gz`). Naive timestamps are read as `America/Chicago`.

```bash
python tools/import_mimic.py --mimic-dir /path/to/mimic-iv --output resources/mimic_iv_study --user-id mimicUser
```

The output folder name has to contain `_study`. The title-bar id is the patient `subject_id`. The case id is the ICU `stay_id`. Repeat `--stay-id` to write only those stays. The default is every stay in `icustays`.

Set `SEMR_PARTICIPANT_PASSWORD`, then run `python manage.py load_resources`. That imports the familiar and select windows and assigns the stays to `mimicUser`. Sign in on the participant login and choose `mimic_iv_study`. A later import does not replace steps already in SQLite. `python manage.py load_resources --reset` loads the studies again and keeps admin accounts.

`tools/mimic_fixture/` is a small synthetic extract that uses the public column names. It is not MIMIC-IV and it needs no credential. The tests import that fixture.

## Environment

| Variable | Role |
| --- | --- |
| `DJANGO_DEBUG` | Default on (`1`, `true`, or `yes`). Set `0`, `false`, or `no` to turn debug off. |
| `DJANGO_SECRET_KEY` | Required when debug is off. While debug is on, settings use an insecure local default. |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated host list. When unset: `localhost`, `127.0.0.1`, `::1`. |
| `SEMR_ADMIN_USERNAME` | Admin username for `bootstrap_admin`. |
| `SEMR_ADMIN_PASSWORD` | Admin password for `bootstrap_admin`. |
| `SEMR_PARTICIPANT_PASSWORD` | Password applied to participant accounts that `load_resources` creates. |
| `SEMR_EYE_TRACKING_MODE` | Factory default for the viewer layout lock. Default off (`0`). When on, the case viewer stays locked at 1920×1080. The case-list checkbox overrides it. |

## Docker

Optional local container. The image is `python:3.12-slim`. The build installs `requirements.txt` and runs `tools/fetch_frontend.py`. On start, the container runs `migrate`, `load_resources`, `bootstrap_admin`, and `runserver 0.0.0.0:8000`.

Compose publishes port 8000, leaves debug on, sets `DJANGO_ALLOWED_HOSTS`, and passes `SEMR_ADMIN_USERNAME`, `SEMR_ADMIN_PASSWORD`, and `SEMR_PARTICIPANT_PASSWORD` into the container. It bind-mounts `resources/` and `db.sqlite3`, so study files and the database stay on the host across a rebuild.

Create the database file first, so the mount is a file:

```bash
touch db.sqlite3
docker compose up --build
```

Export the password variables in that shell before `docker compose`, or place them in a `.env` file beside `docker-compose.yml` for Compose to interpolate. Open http://127.0.0.1:8000/SEMRinterface/ . The container serves the same logins and the same chart. Chart JSON stays in the mounted `resources/` directory.

## Authors

* Andrew J King - Doctoral Candidate (at time of creation)
	* Website (https://www.andrewjking.com/)
	* Twitter (https://twitter.com/andrewsjourney)
* Shyam Visweswaran - Principal Investigator
	* Website (http://www.thevisweswaran.com/)
	* Twitter (https://twitter.com/Shyam_Vis)
* Gregory F Cooper - Doctoral Advisor

## Citation
King AJ, Calzoni L, Tajgardoon M, Cooper G, Clermont G, Hochheiser H, Visweswaran S. A simple electronic medical record system designed for research. JAMIA Open. 2021 July 31;4(3):ooab040.
(<https://academic.oup.com/jamiaopen/article/4/3/ooab040/6332673>)

## Impact
This interface has been used in the following studies:
* Payne VL, Sattar U, Wright M, Hill E, Butler JM, Macpherson B, Jeppesen A, Del Fiol G, Madaras-Kelly K. Clinician perspectives on how situational context and augmented intelligence design features impact perceived usefulness of sepsis prediction scores embedded within a simulated electronic health record. J Am Med Inform Assoc. 2024; ocae089. (<https://doi.org/10.1093/jamia/ocae089>)
* King AJ, Cooper GF, Clermont G, Hochheiser H, Hauskrecht M, Sittig DF, Visweswaran S. Leveraging Eye Tracking to 
Prioritize Relevant Medical Record Data: Comparative Machine Learning Study. J Med Internet Res. 2020;22(4):e15876. 
(<https://www.jmir.org/2020/4/e15876/>)
* King AJ, Cooper GF, Clermont G, Hochheiser H, Hauskrecht M, Sittig DF, Visweswaran S. Using Machine Learning to 
Selectively Highlight Patient Information. J Biomed Inform. 2019 Dec 1;100:103327. 
(<https://www.sciencedirect.com/science/article/pii/S1532046419302461>)
* King AJ, Cooper GF, Hochheiser H, Clermont G, Hauskrecht M, Visweswaran S. Using machine learning to predict 
the information seeking behavior of clinicians using an electronic medical record system. AMIA Annu Symp Proc. 
2018 Nov 3-7; San Francisco, California p 673-682. [Distinguished Paper Nomination] 
(<https://www.ncbi.nlm.nih.gov/pmc/articles/PMC6371238/>)
* King AJ, Hochheiser H, Visweswaran S, Clermont G, Cooper GF. Eye-tracking for clinical decision support: 
A method to capture automatically what physicians are viewing in the EMR. AMIA Joint Summits. 2017 Mar 27-30; 
San Francisco, California p 512-521. [Best Student Paper] (<https://www.ncbi.nlm.nih.gov/pubmed/28815151>)
* King AJ, Cooper GF, Hochheiser H, Clermont G, Visweswaran S. Development and preliminary evaluation of a 
prototype of a learning electronic medical record system. AMIA Annu Symp Proc. 2015 Nov 14-18; San Francisco, 
California p.1967-1975. [Best Student Paper] (<https://www.ncbi.nlm.nih.gov/pmc/articles/PMC4765593/>)

## License

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
