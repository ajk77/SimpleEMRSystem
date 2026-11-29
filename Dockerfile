FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
WORKDIR /code

COPY requirements.txt /code/
RUN pip install --no-cache-dir -r requirements.txt

COPY . /code/
# Chart scripts are gitignored. Fetch them while the build has network access
# so a lab container does not depend on a CDN when the chart page is opened.
RUN python tools/fetch_frontend.py

RUN chmod +x /code/docker-entrypoint.sh

EXPOSE 8000
ENTRYPOINT ["/code/docker-entrypoint.sh"]
