# Put it online in about 15 minutes

You need a GitHub account and a free Render account. No card, password or key goes into the code.

## 1. GitHub

The code is already in a public repository: https://github.com/aryano06-paul/swiftship-money-finder

Get it on your own computer:

```
git clone https://github.com/aryano06-paul/swiftship-money-finder.git
cd swiftship-money-finder
```

You should see folders called `app`, `pipeline` and `seed`.

If you ever need to push it to a new repository instead, create an empty **public** one on github.com (no README), then:

```
git remote set-url origin https://github.com/USER/REPO.git
git push -u origin main
```

| If you see | Do this |
|---|---|
| `Repository not found` | Check the address. Sign in to GitHub in the window that opens |
| `rejected ... fetch first` | The new repository was not empty. Run `git pull --rebase origin main`, then push again |
| `Authentication failed` | GitHub does not accept your account password here. Use the browser sign-in window |

## 2. Render

1. Open https://dashboard.render.com and sign in with GitHub.
2. Click **New**, then **Blueprint**.
3. Choose `swiftship-money-finder`. If it is not listed, click the link to configure GitHub access and allow this repository.
4. Give the blueprint any name. Render finds `render.yaml` and shows one web service on the free plan.
5. Click **Deploy Blueprint** (it may say **Apply**).
6. Open the service and watch the log. After a few minutes it should say `Application startup complete` and the service turns **Live**.
7. The address at the top looks like `https://swiftship-money-finder.onrender.com`. Render adds letters if that name is taken. Open it.

You should see the same total as on your own computer.

If **Blueprint** gives you trouble, use **New > Web Service** and enter the values from `render.yaml` by hand:
build command `pip install -r requirements.txt`, start command `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, health check path `/health`, instance type **Free**, and an environment variable `PYTHON_VERSION` with the value in that file.

| If the log says | Do this |
|---|---|
| `No open ports detected` | The start command is missing `--host 0.0.0.0 --port $PORT` |
| `ModuleNotFoundError: No module named 'app'` | The root directory setting must be empty |
| `Could not find a version that satisfies` | Check that `PYTHON_VERSION` is set as in `render.yaml` |
| Health check failed | The path must be `/health`, with the slash |

## 3. Put the live link in the README

In `README.md`, replace `add after deployment` with your address. Then:

```
git add README.md
git commit -m "Add the live link"
git push
```

Render deploys again by itself. That is expected.

## 4. Check like a stranger

Open a private window (Ctrl+Shift+N) where you are signed in to nothing. Open both links.

- GitHub: the README shows, without asking you to sign in. If you get a 404, the repository is private. Change it under **Settings > General > Danger Zone**.
- Render: the dashboard loads. Open each of the three pages, open a problem, try each filter and open a dispute email. Try it once on your phone.

## 5. The free plan sleeps

A free Render service goes to sleep when nobody uses it. The next visit can take about a minute. Open the live link a few minutes before you submit, and again before the interview.

The free plan also forgets its files when it restarts. This is fine here: the app rebuilds its database from the sample files when it starts.
