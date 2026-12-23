# Kontrolrammeværk: jeres eget kontrolkatalog

Et kontrolrammeværk er det katalog, jeres kontroller henviser til: ISO/IEC
27001 Annex A (2022 eller 2013), CIS Controls, GDPR, NIST CSF, en
myndigheds krav eller jeres eget interne katalog. RiskMesh gemmer jeres
katalog og viser, hvordan jeres kontroller dækker det: hvilke katalogkontroller
der har en af jeres kontroller på plads, hvilke der kun er planlagt, hvilke der
ingen har, og det forventede tab i risiciene bag hver.

[English version](FRAMEWORKS.md)

## Kataloget er jeres

Et katalog er et ark (Excel eller CSV) eller en JSON-fil med én række per
katalogkontrol:

| Kolonne | | Eksempel |
|---|---|---|
| Id (eller *Kontrol id*) | skal med | A.8.8 |
| Titel | valgfri | jeres egen titel |
| Tema | valgfri | Technological |
| Svarer til (eller *ISO 27001:2013*) | valgfri | A.12.6.1, A.18.2.3 |
| Beskrivelse | valgfri | jeres egen vejledning |

Overskriftsrækken må gerne stå længere nede end første række.

**RiskMesh indeholder kun numre.** Titlerne i ISO/IEC 27001 og de fleste andre
standarder er ophavsretligt beskyttet. Det samme gælder licenseret indhold som
Unified Compliance Framework. Skriv jeres egne titler, eller eksportér dem fra
jeres egen licenserede kopi. Kataloget bliver i jeres arbejdsområde og er
aldrig en del af selve RiskMesh.

Start med skabelonen, som har de 93 Annex A-numre fra ISO/IEC 27001:2022 og
deres temaer:

```
riskmesh frameworks template iso-27001-2022.xlsx
riskmesh frameworks import iso-27001-2022.xlsx --name "ISO/IEC 27001:2022"
```

I skrivebordsprogrammet: *Kontroller > Dækning af rammeværk… > Skabelon til
ISO 27001:2022…* og *Importér et katalog…*.

Et katalog er referencedata: det tjekkes og vises, før det gemmes, filen
arkiveres, og importeres det igen under samme navn, bliver det en ny version.
Flere kataloger kan ligge side om side. Et katalog ændrer ingen risiko eller
beregning.

## Secure Controls Framework og OSCAL-kataloger

**Secure Controls Framework (SCF)** kobler hver af sine kontroller til kravene
i et par hundrede rammeværk. Hent den fulde JSON (`scf-full-*.json`) fra
securecontrolsframework.com, læs deres brugsvilkår, og importér den, som den
er:

```
riskmesh frameworks sources scf-full-2026.4.json      # de rammeværk, den kobler til
riskmesh frameworks import scf-full-2026.4.json        # som "SCF 2026.4"
```

Hver SCF-kontrol bliver en katalogkontrol med sit nummer (fx `GOV-01`), navn,
domæne og beskrivelse. De krav, den kobler til i de valgte rammeværk, bliver
dens tilsvarende numre, hver med et præfiks, så to rammeværks numre aldrig
ligner hinanden. Som standard:

| SCF-rammeværk | Præfiks | En af jeres kontroller henviser til |
|---|---|---|
| ISO 27002 2022 | `A.` | `A.8.8` (Annex A i ISO 27001:2022) |
| CIS CSC 8.1 | `CIS ` | `CIS 7.1` |
| EMEA EU GDPR 2016 | `GDPR ` | `GDPR Art. 32.1` |
| EMEA EU NIS2 2022 | `NIS2 ` | `NIS2 Art. 21.2(d)` |
| EMEA EU DORA 2023 | `DORA ` | `DORA Art. 9.2` |
| NIST CSF 2.0 | intet | `PR.AA-01` |

`--map "RAMMEVÆRK=PRÆFIKS"`, gentaget, vælger andre i stedet (navnene som
`frameworks sources` viser dem). Et litra som `Article 32.1(b)` tæller også for
hele punktet (`Art. 32.1`). *Article*, *Art.* og *Art* er det samme.

Jeres kontroller bliver ved med at henvise til de rammeværk, I kender. SCF's
dækning viser, hvilke af dens kontroller de opfylder via de referencer, og
hvilke der ingen har. Kun det uddrag, RiskMesh beholder (cirka en halv
megabyte), gemmes, og det ligger i jeres arbejdsområde.

**OSCAL-kataloger** (`{"catalog": ...}`, fx NIST SP 800-53 eller SCF som OSCAL)
læses på samme måde: hver kontrol og udvidelse efter sin label, med titel,
gruppen som tema og sin ordlyd som beskrivelse.

## Én kontrol, flere rammeværk

Hver kontrol har sine *Referencer til rammeværk* i kontroldialogen (*ISO 27001*
i Excel-projektmappen). Det er en liste, så én kontrol kan opfylde flere
rammeværk på én gang, fx `A.8.8, CIS 7.1, GDPR Art. 32`. Hvert gemt katalog
tæller de referencer, det kender, og dets dækning viser kontrollen under hver af
dem.

Referencerne sammenlignes med katalogets numre uden hensyn til store og små
bogstaver, mellemrum eller et foranstillet *A.*: `A.8.8`, `a 8.8` og `8.8` er
det samme. En reference, der ikke ligner et 2022-nummer, gemmes som skrevet, fx
`A.12.6.1` eller `CIS 7.1`.

**Giv hvert rammeværks numre et præfiks** i dets katalog (`CIS 7.1`, `GDPR
Art. 32`, `NIS2 21.2.a`), medmindre det er ISO 27001's. Et nøgent `7.1` ville
også matche ISO's A.7.1, og importen advarer om det.

**Med AssuranceMesh** henter `riskmesh sync` referencerne til alle rammeværker
og ikke kun ISO 27001. AssuranceMesh holder rammeværket adskilt fra nummeret, så
her skrives de sammen: `CIS Controls` 7.1 bliver til `CIS 7.1`, og andre
rammeværker får deres eget navn foran, fx `Adgangspolitik 4.2` for en intern
politik. Skriv numrene på samme måde i kataloget. Udgaven er ikke en del af
referencen.

## Fra 2013 til 2022

Et ISMS bygget på ISO/IEC 27001:2013 har ofte stadig kontroller, der henviser
til 2013-numrene. Skriv de 2013-numre, hver 2022-kontrol svarer til, i kolonnen
*ISO 27001:2013* i 2022-kataloget (sammenhængen står i ISO/IEC 27002:2022 Annex
B, eller brug jeres egen). En af jeres kontroller, der henviser til A.12.6.1,
tæller så med under A.8.8, og dækningen viser, hvilket gammelt nummer den kom
ind via. Sammenhængen er mange-til-mange: ét 2013-nummer kan stå under flere
2022-kontroller og tæller med under hver af dem.

Gem også 2013-kataloget, hvis I stadig rapporterer efter det. Referencer, der
findes i et andet gemt katalog, vises ikke som ukendte.

## Dækningen

*Kontroller > Dækning af rammeværk…*, `riskmesh frameworks coverage [NAVN]
[--unit ID] [--all]` eller `GET /api/frameworks/coverage?name=&unit_id=`:

| Status | Betyder |
|---|---|
| Dækket | en af jeres kontroller, der henviser til den, er implementeret |
| Delvist | den bedste er i gang, med en andel på plads |
| Kun planlagt | de kontroller, der henviser til den, er planlagte |
| Ingen kontrol | ingen af jeres kontroller henviser til den |

For hver katalogkontrol: jeres kontroller, det forventede tab om året i de
risici, de virker på, og de åbne fund på den (på de kontroller, eller med dens
nummer eller et tilsvarende nummer som Annex A-reference). Derefter tallene per
tema, og de referencer i jeres kontroller, som intet gemt katalog har
(tastefejl, eller et rammeværk I ikke har importeret).

## Anvendelseserklæringen

For hver katalogkontrol beslutter I, om den er relevant for jer eller ikke
relevant, og hvorfor: anvendelseserklæringen (SoA) efter ISO/IEC 27001 6.1.3 d.
En kontrol, der ikke er relevant, skal have en begrundelse. For en relevant
kontrol er begrundelsen valgfri (en risiko, en lov, en kontrakt). Hver
beslutning gemmer, hvem der besluttede og hvornår, og som enhver ændring står
den i revisionsloggen.

**Begrundet med en risiko.** Efter ISO/IEC 27001 6.1.3 følger kontrollerne af
risikobehandlingen, så den bedste begrundelse for en relevant kontrol er en
vurderet risiko, som den behandler. En relevant beslutning kobles til de
risici. Dialogen sætter fra starten flueben ved de risici, som jeres kontroller
af den allerede virker på. Dækningen og erklæringen viser så risiciene og deres
forventede tab om året, og tæller, hvor mange relevante kontroller der hviler
på en risiko, og hvor mange der slet ingen begrundelse har. En tekst kan stadig
sige det, en risiko ikke kan (en lov, en kontrakt). Slettes en risiko,
forsvinder den fra de beslutninger, den begrundede.

Dækningen kan så skelne mellem et hul og et valg:

| | Ingen af jeres kontroller | En af jeres kontroller |
|---|---|---|
| **Relevant** | et **hul**: vises med rødt og tælles | som det skal være |
| **Ikke relevant** | som det skal være | værd at se på: hvorfor er der en kontrol? |
| **Ikke besluttet** | mangler en beslutning | mangler en beslutning |

I skrivebordsprogrammet: *Kontroller > Dækning af rammeværk…*, vælg en række og
*Relevant…*, *Ikke relevant…* eller *Ikke besluttet* (et dobbeltklik gør det
samme). Filteret *Huller: relevante uden kontrol* viser, hvad erklæringen skal
lukke, og *Endnu ikke besluttet*, hvad der mangler at blive besluttet.

**Jeres eksisterende erklæring** (CSV eller Excel) kan læses, som den er: en
kolonne med kontrollens nummer, en der siger, om den er relevant (*ja/nej*,
*yes/no*, *x*, *relevant/ikke relevant*, *inkluderet/fravalgt*) og eventuelt en
begrundelse og risiciene (deres navne eller id'er, adskilt af komma eller
semikolon). En risiko, der ikke findes i registret, vises, og resten af rækken
gemmes. Enten gemmes det hele, eller intet. Rækker, der hverken siger ja
eller nej, numre katalogets ikke har, og fravalg uden begrundelse udelades og
vises.

**Erklæringen som projektmappe**: hver katalogkontrol, om den er relevant og
hvorfor, jeres kontroller, der opfylder den, og hvor langt de er implementeret,
hvem der besluttede og hvornår.

```
riskmesh frameworks soa-import vores-soa.xlsx --framework "ISO/IEC 27001:2022"
riskmesh frameworks decide A.7.1 --not-relevant --why "Vi lejer pladser i et kontorfællesskab"
riskmesh frameworks decide A.8.8 --relevant --risk "Ransomware" --risk "Datalæk fra webappen"
riskmesh frameworks soa anvendelseserklaering.xlsx
```

En beslutning hører til katalogets navn og kontrollens nummer, så den gælder for
hver version af kataloget, der beholder nummeret.
