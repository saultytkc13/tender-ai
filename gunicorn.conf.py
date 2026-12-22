# gunicorn reads this file automatically when started from this folder, so it
# applies whether the start command comes from the Procfile or a dashboard.
#
# One analysis can wait on the AI for a minute or more. Threads keep the rest of
# the site responsive meanwhile, and the longer timeout stops it being killed.
threads = 4
timeout = 120
