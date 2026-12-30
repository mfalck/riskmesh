# RiskMesh på ti minutter

En kort guide til skrivebordsprogrammet, bygget på den opdigtede
demovirksomhed. Hvert trin siger, hvor du skal klikke, og hvad du skal se
efter. Navnene i *kursiv* er sider i menuen til venstre eller punkter i
menuerne, sådan som de hedder, når programmet er på dansk (*Hjælp > Sprog…*).
Menuen begynder med de ti sider, de fleste har brug for: Klik på *Vis alle
sider* nederst i den for at se dem alle.

[English version](QUICK_GUIDE.md)

## 1. Start med demoen

```
riskmesh gui
```

Eller brug genvejen, hvis RiskMesh er installeret med
[installationsscriptet](INSTALL_WINDOWS.md).

*Filer > Indlæs eksempeldata…* indlæser en opdigtet virksomhed med syv
risici, kontroller, incidents og fund. Den er markeret som demodata, og intet
i den er virkeligt. *Hjælp > Rundvisning i demodata* viser de næste skridt; et
dobbeltklik fører dig derhen.

Brug et arbejdsområde for sig selv til demoen (*Filer > Skift
arbejdsområde…*), så jeres egne data og demoen aldrig blandes.

## 2. Overblikket: hvad ser jeg på først?

*Overblik* viser hele registeret: antallet af risici, det forventede tab om
året og de største risici. *Vis som* skifter visning:

| Vis som | For | Eksempel i demoen |
|---|---|---|
| Ledelse | direktionen | det forventede tab er ca. 850.000 kr. om året, ét år ud af hundrede koster 6 mio. kr. eller mere, og *IT risk tolerance* er overskredet |
| Risikomanager | den, der holder registeret | *Fire at headquarters* har ingen ejer; fire risici har ingen implementeret kontrol |
| Risikoejer | én person | Jane Doe (CIO) ejer *Database outage* og *Ransomware attack* og fem kontroller |

Passer dit logins e-mail eller navn til en person i registeret, starter
RiskMesh med din egen visning som risikoejer.

## 3. Vurdér en risiko

*Risici > Ny risiko*. En risiko skal have:

- **en enhed** (hvor den hører til i organisationen) og **en ejer**;
- **hvor ofte** den sker: min., sandsynligt og maks. antal hændelser om året
  (fx et databasenedbrud 0,5 / 2 / 4 gange om året);
- **hvad én hændelse koster**: min., sandsynligt og maks.
  (fx 20.000 / 80.000 / 400.000 kr.);
- **estimaternes kilde**: vurdering, data eller kalibrerede eksperter. Den
  siger, hvor usikre tallene er.

Dialogen viser det forventede tab og niveauet, mens du skriver. *Brutto* er
uden kontroller, *netto* er efter de kontroller, der er på plads.

**Har I allerede et regneark?** *Risici > Importér ark…* læser jeres eget
register, som det er (engelske eller danske kolonnenavne). Du ser hver række,
før noget gemmes. En samlet score eller en farve gemmes som et udkast, der skal
vurderes: den siger ikke, hvad sandsynligheden og konsekvensen var. *Ark til
udsendelse…* laver en projektmappe, som en afdeling kan udfylde og sende
tilbage.

## 4. Tilføj en kontrol, og se hvad den er værd

*Kontroller*: knyt kontrollen til de risici, den virker på, og sig hvad den
gør: den andel af hændelserne, den forhindrer, eller den andel af tabet, den
fjerner.

Eksempel: *Four-eyes approval of payments* halverer hændelserne i *Payment
fraud*. Det forventede tab falder fra ca. 177.000 til 88.500 kr. om året, for
25.000 kr. om året.

*Beslutninger* rangordner de planlagte kontroller efter, hvad de fjerner, målt
mod hvad de koster. *Planlæg inden for budget* vælger det bedste sæt til et
budget. I demoen er *Call-back verification of new payees* den første, der
skal gøres. Med *Også forsikring* kan planen også vælge en foreslået police.

Står der, at kontrollerne modsiger et estimat efter kontroller, så ret det ene
eller det andet. Er estimatet rigtigt alligevel, så skriv hvorfor med
*Begrund et estimat*.

## 5. Hvad gør vi ved risikoen?

Risikodialogen har *Behandling og gennemgang*: reducér den, overfør den, undgå
den eller acceptér den, hvorfor, og hvornår den næste gang skal gennemgås.

*Risikoaccepter* viser, hvem der har besluttet at leve med en risiko, hvorfor,
hvor meget af den og hvor længe. Vi, en kunde og en myndighed accepterer hver
for sig: ingen af dem gælder for en anden. En accept skal besluttes igen, når
den udløber, eller når det forventede tab eller tabet i de værste 1 % af årene
siden er steget med mere end 5 %.
RiskMesh accepterer aldrig noget selv, og ingen tal afhænger af det.

*Forsikring* rummer policerne med selvrisiko, limit og præmie og
viser tabet før og efter dem. Demoen har en cyberpolice og en ejendomspolice.

## 6. Hvad hænger sammen?

*Afhængigheder > Hvad der fejlede* viser de kontroller og leverandører, der har
svigtet, og hvad de er knyttet til. I demoen fejlede *Four-eyes approval of
payments* sin seneste test, med *Payment fraud* bag sig, og fire risici har
ingen implementeret kontrol. *Følg relationerne* begynder ved en kontrol, en
leverandør, en service, en kunde, en risiko eller et fund og viser, hvad det
berører, og hvad der står bag. En relation er ikke en årsag: den siger, hvor
du skal kigge.

## 7. Organisationen, også på tværs

*Organisation* er linjeorganisationen: enheder, underenheder og deres
risikoejere. En enheds tal omfatter enhederne under den.

*Matrix* ser på tværs af linjerne: efter produkt, projekt eller land. Tilføj
en dimension (fx *Produkt*), dens værdier, og vælg hver enheds værdi. En
risiko, som flere værdier deler, tæller med i hver af dem, men kun én gang i
totalen. Med afhængighed kommer de risici med, der har deres dårlige år
samtidig.

## 8. Appetit: hvor meget må vi tabe?

*Appetit* rummer udsagn som "IT-tab over 2 mio. kr. højst én gang på 50 år".
RiskMesh sammenligner dem med den beregnede tabskurve. I demoen er *IT risk
tolerance* overskredet: chancen for at tabe mere end 2 mio. kr. er ca. 2,4 %,
ikke 2 %, og for mere end 0,5 mio. kr. ca. 17 %, ikke 10 %.

## 9. De dårlige år

*Analyse > Kør* beregner hele registeret: det forventede tab, det dårlige år
(P90) og tabskurven. P99 står for sig: få data når så langt ud, så læs den som en
retning, ikke et beløb. *Aggregering* og *Heatmap* viser det per enhed og
niveau. *Følsomhed* viser, hvilke estimater totalen afhænger mest af: brug
din tid på dem.

Sker de dårlige ting ofte samtidig? *Beregning > Haleafhængighed…* prøver det
af: hvad det dårlige år koster, hvis risiciene svigter samtidig oftere, end
deres korrelation siger.

*Modelkort…* siger, hvad tallene hviler på, og hvad de må bruges til.

## 10. Rapportér og luk

*Rapporter > Luk periode* fryser tallene for en måned, et kvartal eller et
år. Lukkede tal ændres aldrig, og den næste rapport viser ændringen siden.

*Rapporter > Ledelsesrapport…* skriver et Word-dokument eller en
PowerPoint-præsentation til direktionen, på dansk eller engelsk. Den
indeholder et resumé i sætninger, nøgletallene, appetitten, de største
risici, hvem der giver de værste år, de kontroller, der er værd at gøre
næste gang, og hvor meget man kan stole på tallene.

## 11. Hold det i live

| Hvor ofte | Hvad | Hvor |
|---|---|---|
| når det sker | registrér incidents og tab | *Incidents*, *Risikohændelser* |
| hvert kvartal | risikomanagerens huskeliste | *Overblik*, vis som Risikomanager |
| hvert kvartal | test kontrollerne | *Kontroller* (en fejlet test øger risikoen) |
| hvert kvartal | tag stilling til udløbne accepter | *Risikoaccepter* |
| hvert år | genvurdér risiciene | *Risici*, eller send arket ud |
| ved hver lukning | luk perioden, send rapporten | *Rapporter* |

Alt, hvad du ændrer, står i *Revisionslog*, med hvem, hvornår og hvorfor.

## Del data sikkert

Skal du vise nogen et problem eller et eksempel med rigtige data, så lav en
anonym kopi først: *Filer > Anonymisér en fil…*
([ANONYMISE.md](ANONYMISE.md)).

## Sammen med ContractMesh og AssuranceMesh

RiskMesh kan bruges alene, som i denne guide. Bruger I også ContractMesh og
AssuranceMesh, ligger leverandører, services og kunder i det første og
kontroller, tests, fund og erklæringer i det andet. `riskmesh sync` henter dem
hertil, og RiskMesh afviser at ændre dem. Risiciene, estimaterne og en kontrols
værdi bliver i RiskMesh. En kontrol, som AssuranceMesh ikke
konkluderer virker, tæller 0 % af sin virkning: *Ikke konkluderet effektive…*
under *Kontroller* viser hvilke.

## Læs videre

- [CYBER_GUIDE.da.md](CYBER_GUIDE.da.md): RiskMesh til IT- og cybersikkerhed
- [MODEL.md](MODEL.md): hvordan tallene beregnes (engelsk)
- [SHEET_IMPORT.md](SHEET_IMPORT.md): jeres eget ark ind i registeret (engelsk)
- [ROLE_DASHBOARD.md](ROLE_DASHBOARD.md): overblikket per rolle (engelsk)
- [MANAGEMENT_REPORT.md](MANAGEMENT_REPORT.md): rapporten til ledelsen (engelsk)
- [RISK_REGISTER.md](RISK_REGISTER.md): risikoregistret i Excel, til læsning (engelsk)
