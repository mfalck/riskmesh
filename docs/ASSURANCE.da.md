# Erklæringer og revisionens fundlister

To slags papirer fra revisorer kommer ind i RiskMesh:

1. **Leverandørernes erklæringer** (ISAE 3402, ISAE 3000, SOC 1, SOC 2): en
   PDF fra leverandørens revisor om leverandørens kontroller.
2. **Fundlister fra jeres egen revision**: en Excel-liste fra jeres eksterne
   revisor med observationerne, fx i den erklæring I selv giver jeres kunder.

[English version](ASSURANCE.md).

> **Med AssuranceMesh.** Guiden gælder, når RiskMesh bruges alene. Peger `[integration]` på
> [AssuranceMesh](https://github.com/mfalck/assurancemesh), ejer det program erklæringerne og fundene, og RiskMesh
> afviser at indlæse dem. Læs i stedet PDF'en og Excel-listen ind i AssuranceMesh (se dets README), så henter
> `riskmesh sync` dem hertil. Et udkast lavet af RiskMesh kan ikke bruges dér: lav et nyt ud fra PDF'en.

## Leverandørernes erklæringer: PDF → udkast → gennemgang → indlæsning

Hver revisor opstiller erklæringerne på sin egen måde, så RiskMesh indlæser
ikke en PDF direkte. Den læses ind i et **udkast** (en JSON-fil), som du
gennemgår og retter, og det er udkastet, der indlæses. Intet gemmes, som ingen
har set.

```
pip install riskmesh[pdf]                          # PDF-læseren (pdfplumber); install-windows.ps1 har den med
riskmesh assurance extract soc2-2025.pdf soc2-2025.json
# åbn soc2-2025.json, tjek og ret
riskmesh assurance import soc2-2025.json --pdf soc2-2025.pdf --check   # hvad den giver, hvad der er galt
riskmesh assurance import soc2-2025.json --pdf soc2-2025.pdf
riskmesh assurance list                            # erklæringerne og hvad der skal ses på
```

I skrivebordsprogrammet: *Tredjeparter > Erklæringer…* (*Læs en PDF…*, derefter
*Indlæs et gennemgået udkast…*). API'et ligger under `/api/assurance-reports`.

**PDF'en læses på denne computer.** Intet sendes nogen steder hen, og der
bruges ingen AI-tjeneste: læseren leder efter de formuleringer, erklæringer
bruger, på dansk og engelsk. En scannet PDF (billeder uden tekst) afvises: kør
den gennem OCR først.

### Det står i udkastet

| Felt | Fra PDF'en | Du tjekker |
|---|---|---|
| `name` | erklæringens første linje | et navn, du kan genkende |
| `supplier` | leverandøren, hvis navnet står i titlen | **altid**: leverandørens navn i RiskMesh |
| `services` | — | valgfrit: de services, erklæringen dækker |
| `standard`, `type` | ISAE 3402 / 3000, SOC 1 / 2 / 3; type 1 eller 2 (I eller II) | |
| `criteria` | SOC 2: de Trust Services Criteria, der er dækket | |
| `period_start`, `period_end` | "i perioden fra … til …", "for the period … to …" | |
| `issued_on`, `bridge_letter_until` | — | erklæringens dato og en eventuel bridge letter |
| `auditor` | det revisionsfirma, der nævnes oftest | |
| `opinion` | uden forbehold, med forbehold ("bortset fra", "except for"), afkræftende, ingen konklusion | **altid** |
| `subservice_method` | partielle metode (carve-out) eller inklusive metode | |
| `subservice_organisations` | — | de underleverandører, der nævnes; dem, der er leverandører i RiskMesh, kobles |
| `status` | `final` | `draft`, `final` eller `issued` |
| `controls` | tabellerne med testede kontroller: kontrolmål, reference, kontrol, test, resultat, stikprøve og afvigelser | rækker med `"sure": false`, og afvigelserne |
| `cuecs` | kontrollerne hos brugervirksomheden (CUEC) | `controls`: navnene på **jeres** kontroller, der dækker hver |
| `found` | for hvert felt: siden, det kom fra, og om læsningen er sikker | |
| `notes` | det, der ikke blev fundet eller skal tjekkes | |

Afvigelser læses af resultatet: "Ingen afvigelser konstateret" eller "No
exceptions noted" er 0, "2 ud af 40" eller "2 of 40" er 2 i en stikprøve på 40.
Et resultat med andre ord beholdes, markeres usikkert, og afvigelserne står
tomme: udfyld dem. Tabeller, der fortsætter på næste side, samles, når
kolonnerne er de samme.

### Det gør indlæsningen

- Udkastet tjekkes først: en leverandør, service eller kontrol, der ikke findes
  i RiskMesh, en type 2-erklæring uden periode, flere afvigelser end
  stikprøven. Et udkast med fejl gemmes ikke.
- PDF'en arkiveres, som den blev modtaget (SHA-256), og skal være den, udkastet
  blev læst fra.
- **Hver testet kontrol med afvigelser bliver et fund på leverandøren** (kilde
  ISAE 3402, kontrollens reference som kontrolreference, erklæringens navn og
  år) og vises i dækningen af rammeværk. Det handler om leverandørens kontroller,
  så det tæller aldrig med i fejlraten for jeres egne.
- Samme erklæring igen (samme leverandør, navn og periodeslut) erstatter den og
  opdaterer dens fund i stedet for at lægge dem ind to gange.

### Det spørger en gennemgang om

`riskmesh assurance list` (og vinduet) viser for hver erklæring:

- **forældet**: mere end 365 dage efter perioden eller bridge letter;
- **ingen bridge letter** mere end 92 dage efter perioden;
- en konklusion **med forbehold, afkræftende eller ingen konklusion**;
- **kun type 1 for en kritisk leverandør** (kontrollernes funktion er ikke testet);
- **afvigelser uden leverandørens kommentar**;
- **CUEC'er uden en af jeres kontroller**: erklæringen forudsætter, at I gør
  noget, som ingen af jeres kontroller gør;
- **udeladt og ikke registreret**: underleverandører, hvis kontroller
  erklæringen udelader, og som ikke er leverandører i RiskMesh;
- og de kritiske og vigtige leverandører **uden en gældende erklæring**.

## Fundlister fra jeres egen revision (Excel)

`riskmesh findings import` (*Fund > Importér liste...*) læser
revisorens liste, som den kommer:

- **En titellinje over overskrifterne** ("ISAE 3402 Lønportal 2025") læses:
  erklæringens navn, året (det sidste firecifrede årstal) og den service og
  kunde, hvis navne står i den.
- **Report reference** er kontrolreferencen (fx `A.8.8`), gemt som den står;
  numre fra 2013 tæller under 2022-kontrollerne via katalogets 2013-kolonne.
- **Description, Recommendation og Comment** samles i fundets beskrivelse.
- En kolonne, hvis navn ender på **Responsible**, er ejeren; en, der ender på
  **Contact**, er revisorens kontaktperson.
- **Lukkede rækker**: en række med grå baggrund er lukket, og det er en række
  med status *Closed* også. Siger kun den ene af dem lukket, lukkes rækken og
  vises med en advarsel. `--closed-fill D9D9D9` vælger en anden farve. Kun
  `.xlsx` har farver; en CSV bruger status-kolonnen.
- En ukendt status ("Partly remediated") læses som åben, med en advarsel.

```
riskmesh findings import revision-2025.xlsx --type audit --source "Ekstern revision 2025" --date 2026-03-31 --check
riskmesh findings import revision-2025.xlsx --type audit --source "Ekstern revision 2025" --date 2026-03-31 \
    --service "Lønportal" --customer "By A" --year 2025 --status OPEN
```

Det, du angiver (`--report`, `--year`, `--service`, `--customer`), vinder over
titellinjen; `--status` bruges, hvor listen ingen status har. Dialogen i
skrivebordsprogrammet viser, hvad der blev læst af titlen, så du kan rette det,
før noget gemmes.
