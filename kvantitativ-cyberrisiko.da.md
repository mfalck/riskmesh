# Kvantitativ cyberrisiko

Et framework til at gå fra enkeltstående skøn til fordelinger og videre til beslutninger. Det kombinerer
stokastisk tænkning, bayesiansk inferens, beslutningsteori og praktisk modellering af cyberrisiko.

**Sådan bruges det.** Hvert afsnit har et fokus, en bog, et eksempel i Python og en konklusion. Eksemplerne kræver kun
NumPy og SciPy og køres i rækkefølge, fordi de senere bruger funktioner fra de tidligere. Resultaterne under hvert
eksempel er det faktiske output. Alle tal er opfundne og skal erstattes af egne estimater. Beløb er i kroner.

## 1. Kæden fra spørgsmål til beslutning

1. **Spørgsmålet:** Hvilken beslutning skal analysen støtte?
2. **Scenariet:** Hvem gør hvad ved hvilket aktiv, og hvad er konsekvensen? Frekvens og tab skal gælde samme hændelse.
3. **Estimaterne:** Intervaller fra kalibrerede eksperter, opdateret med data.
4. **Modellen:** Antal hændelser pr. år og tab pr. hændelse, lagt sammen til et årligt tab.
5. **Resultatet:** Forventet tab, percentiler og hale, før og efter kontroller.
6. **Opfølgningen:** Ramte estimaterne rigtigt?

## 2. Sandsynlighed og årligt tab

**Bog:** *Introduction to Probability*, Joseph K. Blitzstein og Jessica Hwang.
**Fokus:** Stokastiske variable, forventet værdi og usikkerhed.

Antallet af hændelser følger her en Poisson-fordeling, og tabet pr. hændelse er lognormalt. Hver hændelse skal have
sit eget tab, og årets tab er summen af dem.

```python
import numpy as np

rng = np.random.default_rng(1)
n = 200_000  # simulated years


def annual_losses(counts, draw_losses):
    """Sum one separate loss per event, for every simulated year."""
    losses = draw_losses(counts.sum())
    return np.bincount(np.repeat(np.arange(len(counts)), counts), weights=losses, minlength=len(counts))


def summary(name, x):
    p50, p95, p99 = np.percentile(x, [50, 95, 99])
    print(f"{name:<18} mean {x.mean():>11,.0f}  P50 {p50:>11,.0f}  P95 {p95:>11,.0f}  P99 {p99:>11,.0f}")


counts = rng.poisson(5, n)
correct = annual_losses(counts, lambda k: rng.lognormal(10, 1, k))
wrong = counts * rng.lognormal(10, 1, n)

summary("sum of losses", correct)
summary("count * one loss", wrong)
print(f"exact mean: {5 * np.exp(10 + 0.5):,.0f}")
```

```text
sum of losses      mean     181,776  P50     152,862  P95     431,016  P99     635,654
count * one loss   mean     181,660  P50      99,928  P95     607,359  P99   1,257,116
exact mean: 181,578
```

**Typisk fejl:** `frequency * loss` lader alle årets hændelser koste præcis det samme. Gennemsnittet bliver rigtigt, så
fejlen er let at overse, men medianen bliver for lav og halen alt for tung. Kontrollér altid gennemsnittet mod den
eksakte formel, og kontrollér også fordelingen.

**Poisson er en antagelse:** Den kræver uafhængige hændelser med en kendt, fast rate. Kommer hændelserne i klumper,
eller er raten usikker, varierer antallet mere, og en negativ binomialfordeling passer bedre.

## 3. Bayesiansk opdatering

**Bog:** *Statistical Rethinking*, Richard McElreath.
**Fokus:** Opdatering af viden, usikkerhed og små datamængder.

Eksempel: Hvad er sandsynligheden for mindst ét brud på et år i en sammenlignelig virksomhed? Forhåndsviden er
Beta(2, 8), altså omkring 20 %. Derefter observeres 3 virksomheder med brud blandt 50, hver fulgt i ét år.

```python
from scipy import stats

prior_a, prior_b = 2, 8
breached, companies = 3, 50  # companies, each observed for one year

posterior = stats.beta(prior_a + breached, prior_b + companies - breached)
low, high = posterior.ppf([0.05, 0.95])
print(f"prior mean     {prior_a / (prior_a + prior_b):.1%}")
print(f"data alone     {breached / companies:.1%}")
print(f"posterior mean {posterior.mean():.1%}, 90% interval {low:.1%} to {high:.1%}")

rate = -np.log(1 - posterior.mean())
print(f"as a Poisson rate: {rate:.3f} breaches a year")
```

```text
prior mean     20.0%
data alone     6.0%
posterior mean 8.3%, 90% interval 3.4% to 14.8%
as a Poisson rate: 0.087 breaches a year
```

**Enheden er afgørende.** De 50 skal være virksomhedsår. Er de systemer eller måneder, betyder resultatet noget andet
og kan ikke bruges som årlig frekvens. Det skal også begrundes, at de 50 virksomheder ligner ens egen.

**Vis altid priorens vægt.** Beta(2, 8) tæller som 10 virksomhedsår mod 50 observerede. Prøv også en anden prior: Ændrer
konklusionen sig, bygger den mest på forhåndsskønnet. PyMC er først nødvendig, når modellen ikke har en direkte løsning.

## 4. Risikodrivere

**Bog:** *All of Statistics*, Larry Wasserman.
**Fokus:** Estimation, regression og inferens.

Incidents er antal, så almindelig lineær regression passer dårligt: Den kan forudsige negative antal og antager samme
spredning overalt. En Poisson-regression tager højde for det og kan bruge antallet af assets som eksponering. Data er
her simuleret med en kendt sandhed, så man kan se, om metoden finder den.

```python
from scipy.optimize import minimize

m = 200  # business units, one year each
assets = rng.integers(50, 500, m)
patch_delay = rng.uniform(5, 60, m)  # days
true_effect = 0.02  # each extra day multiplies the rate by exp(0.02)
incidents = rng.poisson(assets * 0.01 * np.exp(true_effect * patch_delay))

X = np.column_stack([np.ones(m), patch_delay])


def negative_log_likelihood(b):
    eta = np.log(assets) + X @ b
    return np.sum(np.exp(eta) - incidents * eta)


start = np.array([np.log(incidents.sum() / assets.sum()), 0.0])
b = minimize(negative_log_likelihood, start, method="Nelder-Mead", options={"xatol": 1e-8, "fatol": 1e-8}).x
mu = assets * np.exp(X @ b)
se = np.sqrt(np.diag(np.linalg.inv(X.T @ (X * mu[:, None]))))
low, high = np.exp(10 * (b[1] + np.array([-1.96, 1.96]) * se[1])) - 1
print(f"10 days more delay: {np.exp(10 * b[1]) - 1:+.0%} incidents (95% interval {low:+.0%} to {high:+.0%})")
print(f"truth: {np.exp(10 * true_effect) - 1:+.0%}")
print(f"dispersion (about 1 fits Poisson): {np.sum((incidents - mu) ** 2 / mu) / (m - 2):.2f}")
```

```text
10 days more delay: +19% incidents (95% interval +14% to +24%)
truth: +22%
dispersion (about 1 fits Poisson): 0.92
```

**Typiske fejl:**

- **For få data.** Med tre observationer og tre parametre passer modellen altid perfekt og siger intet.
- **Årsag og sammenhæng.** En koefficient viser, hvad der følges ad. Enheder med lang patch delay kan også være
  dårligere på andre områder, og så løser hurtigere patching ikke det hele.
- **Overspredning.** Er dispersion klart over 1, er intervallerne for smalle. Brug da negativ binomial regression.

## 5. Forecasting og kalibrering

**Bog:** *Superforecasting*, Philip E. Tetlock og Dan Gardner.
**Fokus:** Kalibrering og sandsynlighedsvurderinger, der kan efterprøves.

Brier-scoren er den gennemsnitlige kvadrerede afstand mellem forudsigelse og udfald; lavere er bedre. Den siger først
noget, når den sammenlignes med en simpel basisrate. Intervaller kontrolleres ved at tælle, hvor ofte de rammer.

```python
def brier_score(predictions, outcomes):
    return np.mean((np.asarray(predictions) - np.asarray(outcomes)) ** 2)


pred = np.array([0.10, 0.70, 0.10, 0.20, 0.80, 0.05, 0.30, 0.60, 0.10, 0.20])
outcomes = np.array([0, 1, 0, 0, 1, 0, 1, 0, 0, 0])
base_rate = 0.25  # must be known before the outcomes, for example from earlier years

score, reference = brier_score(pred, outcomes), brier_score(np.full(len(pred), base_rate), outcomes)
print(f"Brier score {score:.3f}, base rate {reference:.3f}, skill {1 - score / reference:+.0%}")

# 20 estimates with a 90% interval, 13 of which held the actual value
hits, total = 13, 20
print(f"coverage {hits / total:.0%}; chance of {hits} or fewer if truly 90%: {stats.binom.cdf(hits, total, 0.9):.1%}")
```

```text
Brier score 0.109, base rate 0.212, skill +49%
coverage 65%; chance of 13 or fewer if truly 90%: 0.2%
```

**Konklusion:** Ti forudsigelser er for få til en dom over en ekspert; saml dem over tid. Rammer 90 %-intervaller kun i
65 % af tilfældene, er de for smalle, og eksperten bør øve sig med kalibreringsspørgsmål.

## 6. Fordelinger i stedet for ét tal

**Bog:** *The Flaw of Averages*, Sam L. Savage.
**Fokus:** Hvorfor et gennemsnit ikke kan stå alene.

Spørg eksperten om et interval, og aftal, hvad det betyder. "Højest 20 mio." kan være en absolut grænse eller et tal,
der overskrides i 1 ud af 20 tilfælde. Forskellen er stor i halen.

```python
def lognormal_from_interval(p5, p95):
    """The lognormal whose 5th and 95th percentiles are the expert's 90% interval."""
    z = stats.norm.ppf(0.95)
    return (np.log(p5) + np.log(p95)) / 2, (np.log(p95) - np.log(p5)) / (2 * z)


mu_loss, sigma_loss = lognormal_from_interval(1e6, 20e6)
as_limits = rng.triangular(1e6, 5e6, 20e6, n)
as_interval = rng.lognormal(mu_loss, sigma_loss, n)
summary("absolute limits", as_limits)
summary("90% interval", as_interval)
print(f"above 20m: {np.mean(as_limits > 20e6):.1%} and {np.mean(as_interval > 20e6):.1%}")
```

```text
absolute limits    mean   8,659,540  P50   8,063,187  P95  16,225,498  P99  18,298,863
90% interval       mean   6,790,957  P50   4,464,428  P95  20,152,193  P99  37,443,269
above 20m: 0.0% and 5.1%
```

**Valg af fordeling:** Trekant og PERT har faste grænser og passer til afgrænsede størrelser, for eksempel timer til
genopretning. Lognormal har ingen øvre grænse og passer ofte bedre til tab. Ingen af dem er rigtige pr. automatik.

## 7. Stokastiske processer

**Bog:** *Introduction to Stochastic Processes*, Gregory F. Lawler.
**Fokus:** Poisson-processer og tid mellem hændelser.

Er ventetiden mellem hændelser eksponentiel, er antallet pr. år Poisson-fordelt. Det er samme model set fra to sider.

```python
rate = 2  # events a year
times = np.cumsum(rng.exponential(1 / rate, size=(100_000, 25)), axis=1)  # 25 is far more than one year needs
in_first_year = (times <= 1).sum(axis=1)

print(f"events in a year: mean {in_first_year.mean():.2f}, variance {in_first_year.var():.2f} (equal for Poisson)")
print(f"a year with none: {np.mean(in_first_year == 0):.1%}, exact {np.exp(-rate):.1%}")
print(f"at least one in the next quarter: {1 - np.exp(-rate / 4):.1%}")
```

```text
events in a year: mean 2.00, variance 2.00 (equal for Poisson)
a year with none: 13.5%, exact 13.5%
at least one in the next quarter: 39.3%
```

**Konklusion:** To hændelser om året i gennemsnit giver stadig år helt uden. Et roligt år beviser derfor ikke, at
kontrollerne virker.

## 8. Capstone: en lille FAIR-model

Modellen samler det hele og sammenligner risikoen med og uden en kontrol:

- **Trusselshændelser pr. år:** Poisson med usikker rate (Gamma).
- **Vulnerability:** Andelen af trusselshændelser, der bliver til tab (Beta). Det er ikke en sårbarhed i et system.
- **Tab pr. hændelse:** Lognormal ud fra et 90 %-interval.

```python
def fair(vulnerability_a, vulnerability_b, seed):
    rng = np.random.default_rng(seed)
    threat_rate = rng.gamma(shape=10, scale=0.5, size=n)  # mean 5 a year, uncertain
    vulnerability = rng.beta(vulnerability_a, vulnerability_b, n)
    counts = rng.poisson(threat_rate * vulnerability)
    mu, sigma = lognormal_from_interval(100_000, 5_000_000)
    return annual_losses(counts, lambda k: rng.lognormal(mu, sigma, k))


def report(name, x, limit=10e6):
    var95 = np.percentile(x, 95)
    print(f"{name:<8} mean {x.mean():>9,.0f}  VaR95 {var95:>10,.0f}  CVaR95 {x[x >= var95].mean():>10,.0f}"
          f"  P(loss > 10m) {np.mean(x > limit):.1%}")


before = fair(4, 16, seed=10)  # 20% of threat events cause a loss
after = fair(2, 23, seed=11)  # 8% with the control
report("before", before)
report("after", after)

cost = 500_000  # a year
reduction = before.mean() - after.mean()
print(f"expected reduction {reduction:,.0f} a year, cost {cost:,.0f}, net {reduction - cost:+,.0f}")

parts = [np.percentile(p, 95) for p in np.split(before, 20)]
print(f"simulation error of VaR95: about {np.std(parts, ddof=1) / np.sqrt(20) / np.percentile(before, 95):.1%}")
```

```text
before   mean 1,412,374  VaR95  6,225,178  CVaR95 10,940,599  P(loss > 10m) 1.9%
after    mean   572,391  VaR95  3,131,203  CVaR95  6,549,643  P(loss > 10m) 0.6%
expected reduction 839,984 a year, cost 500,000, net +339,984
simulation error of VaR95: about 0.6%
```

**Sådan læses resultatet:**

- **Mean** er det forventede årlige tab. Det bruges til at sammenligne med en kontrols pris.
- **VaR95** er det tab, som overskrides i 1 ud af 20 år. Det er ikke det værst tænkelige.
- **CVaR95** er gennemsnittet af de værste 5 % af årene og viser, hvor slemt det bliver derude.
- **P(loss > 10m)** kan holdes direkte op mod risikoappetitten.
- **Simulation error** viser kun, om der er simuleret nok. Usikkerheden i estimaterne er næsten altid større.

En kontrol kan være værd at købe, selv om nettotallet er negativt, hvis den bringer sandsynligheden for et uacceptabelt
tab under grænsen. Det er en ledelsesbeslutning, ikke et resultat fra modellen.

**Modellens begrænsninger:** Risikoen regnes alene. I en portefølje kan percentiler ikke lægges sammen, og fælles
årsager, for eksempel samme leverandør, gør de dårlige år værre. Effekten af kontrollen er et skøn og skal efterprøves.

## 9. Anvendelse

**I praksis:** Start med ét scenarie og én beslutning. Skriv antagelserne ned pr. estimat, vis altid før og efter, og
sammenlign estimaterne med det, der faktisk skete.

**I undervisning:** Lad deltagerne vurdere samme scenarie på to måder:

| | GRC-scoring | Kvantitativ risiko |
|---|---|---|
| Svar | "Høj" eller 4 x 4 = 16 | "5 % risiko for mere end X kr. på et år" |
| Usikkerhed | Skjult | Vises som en fordeling |
| Kan lægges sammen | Nej | Ja, ved at simulere samlet |
| Kan sammenlignes med pris | Nej | Ja |
| Kan efterprøves | Vanskeligt | Ja, med Brier-score og dækningsgrad |
| Styrke | Hurtig og let at forstå | Kan støtte valg mellem løsninger |

**Øvelse:** Kør afsnit 2 med begge metoder, og lad deltagerne finde fejlen ud fra percentilerne. Gennemsnittet
afslører den ikke.

## 10. Litteratur

| Bog | Forfatter | Udgave |
|---|---|---|
| [Introduction to Probability](https://www.routledge.com/Introduction-to-Probability-Second-Edition/Blitzstein-Hwang/p/book/9781138369917) | Joseph K. Blitzstein og Jessica Hwang | 2. udgave, CRC Press, 2019 |
| [Statistical Rethinking](https://www.routledge.com/products/9780367139919) | Richard McElreath | 2. udgave, CRC Press, 2020 |
| [All of Statistics](https://link.springer.com/book/9780387402727) | Larry Wasserman | Springer, 2004 |
| [Superforecasting](https://www.penguinrandomhouse.com/books/227815/superforecasting-by-philip-e-tetlock-and-dan-gardner/9780804136709/) | Philip E. Tetlock og Dan Gardner | Crown, 2015 |
| [The Flaw of Averages](https://flawofaverages.com/books) | Sam L. Savage | Wiley, 2009 |
| [Introduction to Stochastic Processes](https://www.routledge.com/Introduction-to-Stochastic-Processes/Lawler/p/book/9781584886518) | Gregory F. Lawler | 2. udgave, Chapman & Hall/CRC, 2006 |
| [How to Measure Anything in Cybersecurity Risk](https://www.oreilly.com/library/view/how-to-measure/9781119892304/) | Douglas W. Hubbard og Richard Seiersen | 2. udgave, Wiley, 2023 |
| [Measuring and Managing Information Risk](https://shop.elsevier.com/books/measuring-and-managing-information-risk/freund/978-0-443-13484-5) | Jack Freund og Jack Jones | 2. udgave, Butterworth-Heinemann, 2025 |

De to sidste handler direkte om cyberrisiko og er de bedste at begynde med til afsnit 5, 6 og 8.
