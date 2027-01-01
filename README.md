# Truvd examples

Test plans to run, change and copy. They test a small shop with an API, web pages and a database, which is in this repo too. See [truvd.com](https://truvd.com) for what Truvd is.

![The shop: a green banner with two cups, and mugs, pots and cups to buy](shop/shop.webp)

## Try them

You need [Truvd](https://truvd.com/docs/install/), and Python 3 for the shop. There is nothing to set up: the plans open the shop themselves, on port 4711.

```sh
git clone https://github.com/truvd/examples && cd examples
truvd plan run examples  # runs all of them, in about a minute
truvd open               # shows the plans and what happened, in your browser
```

Or open this folder in the Truvd desktop app and press Run. When you are done, `python3 shop/shop.py stop` closes the shop.

Browser steps use your Chrome. Without it, run `truvd browser install` once.

## What is here

All plans are in `truvd-plans`. Begin with `examples/start-here`.

Then read `values/save`, `values/change` and `shell/scripts`: they explain how steps work together. Each plan has notes, which also show in the app.

| In `examples` | Shows how to |
|---|---|
| `api/checks`, `api/lists` | Say what must come back, for one value or a whole list |
| `api/wrong-input`, `api/wrong-coupon` | Do one test for each row of values |
| `api/sign-in-methods` | Sign in with a key, Basic, Digest, JWT and OAuth 2 |
| `api/double-click` | Send the same request at the same moment |
| `api/background-job` | Try again until something is ready |
| `api/two-people` | Be several people at once |
| `api/coupon` | Clean up, also after a failure |
| `api/photo`, `api/signed-message` | Send a file, and sign a message |
| `browser/buy` | Go through a shop, from the first page to the order |
| `browser/one-of-everything` | Use boxes, files, tips, themes and the size of a phone |
| `browser/orders` | Prepare with the API, and test the page |
| `browser/authenticator` | Sign in with a code from an authenticator app |
| `browser/hidden-errors` | Find script errors that nobody sees |
| `database/queries`, `database/same-everywhere` | Look into the database, and compare it with the page and the API |
| `values/save` | Save part of an answer, and use it in later steps |
| `values/change` | Change values: text, dates, JSON, codes and lists |
| `values/formulas`, `values/dates` | Work things out, and compare dates |
| `values/made-up-people` | Use new names and email addresses in every run |
| `shell/commands` | Run commands and read what they print |
| `shell/scripts` | Use your own scripts, in the plan or in a file |
| `journeys/customers` | Write a long plan: 12 customers, 145 steps, 4 at the same time |

| Other folders | |
|---|---|
| `fails` | Fails on purpose, to see how Truvd shows what went wrong: `truvd plan run fails` |
| `people` | Asks you something: `truvd plan run people` |
| `shared` | Steps that the other plans use, such as signing in |

## Good to know

- **The values** are in `truvd-plans/.truvd/env/local.yaml`. They are made up, so they are in this repo. In your own project git ignores that folder.
- **In CI:** [`.github/workflows/truvd.yml`](.github/workflows/truvd.yml) runs the plans on GitHub.
- **In VS Code:** with the YAML extension of Red Hat, you get suggestions while you type.
- **The shop** is only for these examples. Don't use its code for a real one.

You may copy and change everything here, see the [license](LICENSE). Something wrong or missing? [Open an issue](https://github.com/truvd/releases/issues/new/choose).
