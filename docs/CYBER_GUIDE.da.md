# RiskMesh til IT- og cybersikkerhed

En kort guide til at bruge RiskMesh som rutinen for informations- og
cybersikkerhedsrisici: fra trusler og svagheder til kontroller, fund,
incidents og hvad ledelsen skal vide. Den bygger på
[QUICK_GUIDE.da.md](QUICK_GUIDE.da.md) og bruger den opdigtede demovirksomhed
(*Filer > Indlæs eksempeldata…*). Navnene i *kursiv* er sider i menuen til
venstre, sådan som de hedder på dansk. Klik på *Vis alle sider* nederst i
menuen, hvis en side ikke er der.

[English version](CYBER_GUIDE.md)

**Sammen med ContractMesh og AssuranceMesh.** Guiden forudsætter, at RiskMesh bruges alene. Bruger I alle tre
programmer, registreres leverandører og services i ContractMesh, og kontroller, test og fund i AssuranceMesh;
`riskmesh sync` henter dem hertil ([sådan er arbejdet delt](../README.md#one-of-three-programs)). Risici, kontrollernes
effekt, KRI'er og incidents holdes under alle omstændigheder her.

**Hold det lokalt.** Pentestrapporter, scanningsresultater og svagheder er
følsomme. Hold dem i et arbejdsområde på din egen computer eller
organisationens server, overvej kryptering af data i hvile
([ENCRYPTION.md](ENCRYPTION.md)), og læg dem aldrig i sager, e-mails eller
offentlige repositories. Skal du vise et eksempel, så lav en anonym kopi
først: *Filer > Anonymisér en fil…* ([ANONYMISE.md](ANONYMISE.md)).

## ISO 27001 eller MITRE ATT&CK?

RiskMesh tager udgangspunkt i **ISO/IEC 27001:2022 Annex A**: hver kontrol kan
have sine Annex A-referencer, fx A.8.8 eller A.5.17. Den danske udgave, DS/EN
ISO/IEC 27001:2023, har samme Annex A. Det er nok til at arbejde med risici,
kontroller, fund og rapporter.

Har I jeres eget kontrolkatalog, eller henviser jeres kontroller også til
2013-udgaven, CIS eller GDPR, så indlæs katalogerne og se dækningen under
*Kontroller > Dækning af rammeværk…* ([FRAMEWORKS.da.md](FRAMEWORKS.da.md)).
Én kontrol kan henvise til flere rammeværk på én gang.

**MITRE ATT&CK er valgfrit.** Det er en offentlig liste over angrebsteknikker,
som giver ét ekstra: dækningsvisningen (afsnit 2), der viser, hvilke
teknikker jeres trusler bruger, som ingen kontrol stopper. Bruger I det ikke,
springer I teknikkerne over, og resten virker som før. De to kan også bruges
sammen: Annex A siger, hvilket krav en kontrol opfylder, ATT&CK siger, hvilke
angreb den stopper.

## 1. Sæt op én gang

### Cyberrisici med tal

Beskriv hver cyberrisiko som et scenarie med en hyppighed og et tab, ikke som
en farve. *Risici > Ny risiko*, risikotype *cyber*:

| Risiko | Hændelser om året (min. / sandsynligt / maks.) | Tab per hændelse (min. / sandsynligt / maks.) |
|---|---|---|
| Ransomware på serverne | 0,05 / 0,2 / 0,5 | 500.000 / 3 mio. / 20 mio. kr. |
| Kompromitteret direktørmail (BEC) | 0,5 / 1 / 3 | 20.000 / 150.000 / 1 mio. kr. |
| Udnyttelse af kundernes webapp | 0,1 / 0,3 / 1 | 100.000 / 800.000 / 5 mio. kr. |

Det er opdigtede eksempler. Brug jeres egne incidents, branchedata eller
kalibrerede eksperter, og angiv hvilke i *Estimaternes kilde*: den afgør, hvor
usikre tallene er.

Med FAIR-metoden har tabet per hændelse en hale ud over maksimum: tabet er
lognormalt, begynder ved minimum, topper ved den mest sandsynlige værdi og har
maksimum som 95. percentil, så ét tab ud af tyve er større end maksimum. Sådan ser cybertab ud. Vælg kun den afgrænsede
PERT (`loss_tail: "pert"`), når maksimum virkelig er et loft.

### Ét angreb, flere udfald

Ransomware med dobbelt afpresning er ét angreb med mere end ét udfald: hvert
angreb koster genetablering og nedetid, og nogle af dem lækker også data med
underretning, mulig bøde og tabte kunder. Gør ikke lækket til en selvstændig
risiko: så tæller hvert læk som et ekstra angreb, og de to rammer aldrig i
samme år oftere end tilfældigt. Gør det i stedet til én hændelse med flere
konsekvenser (*Risici > Ny risiko > Hændelser > Tilføj hændelse > Tilføj
konsekvens*), og angiv i *Sker i*, hvor stor en andel af angrebene hver
konsekvens følger med:

| Konsekvens | Tab (P10 / P90) | Sker i |
|---|---|---|
| Genetablering og nedetid | 200.000 / 4 mio. kr. | 100 % |
| Datalæk: underretning, bøde, tabte kunder | 500.000 / 15 mio. kr. | 30 % |

Angrebets hyppighed tælles én gang. Det forventede tab er genetableringen plus
30 % af lækket, og de dårlige år har begge dele. Begge beregningsmotorer regner
det eksakt.

**En kompromitteret leverandør** fungerer på samme måde: en risiko, der
*Kommer fra leverandører* (hosting- eller SaaS-leverandøren), med hændelsen
*Leverandør kompromitteret*. Går leverandøren også ned, så sæt flueben i *En
hændelse tager services ned*, og angiv i *Tager dem ned i*, hvor stor en andel
af kompromitteringerne der giver nedbrud: hver af dem koster så sine
nedbrudstimer for jer og jeres kunder. Konsekvenserne lægger det til, som nedbruddet ikke
dækker, fx jeres data lækket fra leverandøren i 40 % af kompromitteringerne.

### Kontroller med ISO 27001

For hver kontrol i *Kontroller*:

- **ISO/IEC 27001:2022 Annex A**: referencen, fx A.8.8 (styring af tekniske
  sårbarheder) eller A.5.17 (autentifikationsinformation). RiskMesh tjekker
  numrene mod jeres gemte kataloger. 2013-numre (fx A.12.6.1) kan stå ved
  siden af 2022-numrene og tæller med, når 2022-kataloget har dem i kolonnen
  *ISO 27001:2013* ([FRAMEWORKS.da.md](FRAMEWORKS.da.md));
- **effekten**: den andel af hændelserne, den forhindrer, eller den andel af
  tabet, den fjerner (MFA på fjernadgang kan måske forhindre 60-80 % af de
  hændelser, der kommer ind via stjålne logins);
- **hvor hurtigt den opdager og reagerer**, for opdagende og korrigerende
  kontroller (*Opdager inden for*, *Reagerer inden for*, i timer). Med begge
  varer et nedbrud højst den hurtigste opdagelse plus den hurtigste reaktion
  blandt de kontroller, der virker i den hændelse (hver fejler efter sin
  fejlrate). *Kontroller > Opdagelse og reaktion…* (`riskmesh
  response-times`) viser de nedbrudstimer, det giver, og om risikoens timer
  efter kontroller stemmer;
- **en ejer** og hvad den koster;
- valgfrit: de **ATT&CK-mitigations**, den implementerer, fx M1032
  (multifaktorautentifikation).

Angiv kontrollen på et fund: et fund med kun en ISO-reference tæller ikke for
nogen kontrol, medmindre I vælger at tælle fund efter reference, og en
leverandørs fund tæller aldrig mod jeres egne kontroller.

### Hvem, hvordan og hvorfor: *Trusler*

- **Trusselsaktører**: hvem kunne gøre det, fx en ransomwaregruppe, en
  fakturasvindler eller en skødesløs medarbejder. Hver har en type, et motiv
  og en formåen fra 1 til 5.
- **Trusler**: hvad der kunne ske. Valgfrit med de ATT&CK-teknikker, den
  bruger. Eksempel: *Ransomware gennem phishing eller stjålne VPN-logins*
  bruger phishing (T1566), eksterne fjerntjenester (T1133), gyldige konti
  (T1078) og kryptering med skade for øje (T1486).
- **Svagheder**: hvorfor det kunne lykkes her. Eksempler: *VPN-udstyr
  patches sent*, *Ingen MFA på webappens administratorlogins*. Knyt aktiverne
  og CVE-numrene til.

Knyt hver trussel og svaghed til dens risici i risikodialogen.

Bruger I ATT&CK, så indlæs MITREs katalog én gang (MITREs
`enterprise-attack.json`), så teknik-id'erne tjekkes og får deres navne:

```
riskmesh reference attack enterprise-attack.json
```

### Leverandører

*Tredjeparter*: de leverandører og services, I er afhængige af (hosting,
cloud, betaling), hvad et nedbrud koster per time, og deres fund. En
leverandør, der bliver kompromitteret og ikke kun går ned, er en risiko med
flere udfald, se ovenfor. Det er også,
hvad en DORA-kundes informationsregister skal bruge (`riskmesh third-party
dora`).

**Hvor længe må den være nede?** Giv hver kritisk service dens
*Nedbrudstolerance* i timer (den maksimalt acceptable afbrydelse) og den
*Accepteret sandsynlighed om året ud over den*. *Tredjeparter >
Nedbrudstolerance…* (`riskmesh third-party tolerance`) viser så pr. service
sandsynligheden om året for et nedbrud, der varer længere, cirka hvor ofte,
sandsynligheden for et nedbrud ud over RTO, og hvilke risici det kommer fra.
En backupleverandør begrænser nedbruddet til failover-tiden. Angiv i *Failover
svigter i*, hvor ofte skiftet ikke virker, når der er brug for det: en utestet
failover, eller en årsag, der rammer begge sider, giver hele nedbruddet. Er det
ikke angivet, regnes failover for altid at virke.

**Hvad kan en kunde kræve?** En kundes *Loft over bod* gælder pr. nedbrud, og
*Loft over bod pr. år* begrænser al bod i et år. Konsekvenserne pr. kunde
vises med og uden loftet, og rapporternes totaler og appetit trækker det fra.

**At skifte en leverandør ud.** For kritiske og vigtige leverandører registreres
exit-planen som data: hvor mange uger et skifte tager, hvad det koster, hvortil,
og hvornår planen sidst blev testet. Leverandørgennemgangen peger på en plan,
der ikke er testet, og en kontrakt, der udløber, før et skifte kan nås.
*Koncentration* viser den tier, leverandørens eksponering kalder på,
og hvilke leverandører der har en for lav tier.

**Ville det være en større hændelse?** *Tredjeparter > Større hændelser efter
DORA…* (`riskmesh significance --dora`) viser, hvor ofte én hændelse ville være
en større IKT-relateret hændelse: den rammer en kritisk service og opfylder
mindst to andre kriterier. Vælg perspektiv: som finansiel enhed er det pr.
risiko; som IKT-leverandør til finansielle enheder er det pr. kunde under DORA,
fordi hver kunde klassificerer med sine egne klienter og omkostninger: hvor
ofte en hændelse tager dens services ned, længere end tærsklen for varighed, og
større efter kundens eget tab pr. nedbrudstime, hvis I kender det. Tre af de
seks kriterier er modelleret (berørte kunder, varighed og økonomisk
konsekvens), og en risiko uden nedbrudstimer vises som "kan ikke vurderes" i
stedet for 0. Den økonomiske tærskel følger arbejdsområdets valuta. Tærsklerne er vores
læsning af Delegeret Forordning (EU) 2024/1772 og sættes i `[dora]` i
konfigurationen. Få dem bekræftet juridisk.

## 2. Mangler der noget? Dækningsvisningen (ATT&CK)

*Trusler > Dækning* viser de ATT&CK-teknikker, jeres trusler bruger, og om en
kontrol på plads stopper dem, med hullerne først og sorteret efter det
forventede tab bag dem. En teknik tæller kun som dækket, når kontrollerne på
den stopper den mindst 90 % af tiden: på plads, virkende (deres fejlrater) og
med så meget, som de sænker hyppigheden (deres frekvensreduktion). En kontrol,
der kun sænker tabet, som backup, stopper ikke en teknik. Beløbet ved
hullerne er hele det forventede tab for de risici, der har et hul: hvor I skal
kigge først, ikke hvad hullerne koster.

*Eksportér ATT&CK Navigator-lag...* skriver det samme som et lag til MITREs
ATT&CK Navigator (*Open Existing Layer*), så hullerne kan vises i et kendt
billede.

Uden ATT&CK er spørgsmålet det samme, bare stillet risiko for risiko: har hver
væsentlig cyberrisiko en implementeret kontrol? *Overblik*, vist som
Risikomanager, lister de risici, der ingen har.

## 3. Rutinen

| Hvor ofte | Hvad | Hvor |
|---|---|---|
| Når det sker | Registrér incidenten. Indberetningsuret starter: for NIS2 en tidlig varsling inden for 24 timer og en underretning inden for 72 timer ved en væsentlig hændelse, og besked til de kunder, hvis kontrakter kræver det. Kunder under DORA får en note, da de selv skal klassificere hændelsen og indberette den, hvis den er større. *Markér som sendt nu* registrerer hver indberetning. | *Incidents* |
| Når det sker | Tab og nærved-hændelser på den risiko, de hører til: de bliver de data, estimaterne tjekkes mod. | *Risikohændelser* |
| Efter hver scanning | Importér scanningseksporten (Qualys, Nessus, OpenVAS eller en hvilken som helst CSV). Filen arkiveres, som den blev modtaget. Indlæs derefter det nyeste CISA KEV-katalog og FIRST's EPSS-fil som referencedata (`riskmesh reference fetch all` eller *Hent EPSS og KEV*), og se på *Udnyttede sårbarheder…*: det, der er kendt udnyttet, patches først. | `riskmesh vulns import`, *KRI'er* |
| Hver måned | KRI'erne: kritiske patches inden for 14 dage, åbne kritiske sårbarheder, fund over deres frist, klikrate ved phishing. En gul eller rød KRI kan foreslå et nyt niveau for sin driver, fx *Patch and access hygiene*, som så flytter de risici, der afhænger af den. | *KRI'er*, *Drivere* |
| Efter hver revision eller pentest | *Fund > Importér liste...* (CSV eller Excel), knyttet til jeres kontroller eller til Annex A. Fund på en kontrol tæller med i, hvor ofte den svigter, så en kontrol med gentagne fund er mindre værd i tallene. | *Fund* |
| Hvert kvartal | Test nøglekontrollerne, og brug den fejlrate, testene foreslår: en kontrol, der er implementeret med *Implementér valgte* under *Beslutninger*, hæver så sine risici igen. Gå risikomanagerens huskeliste igennem, som også viser risici, hvis estimat ikke længere passer med kontrollerne. | *Kontroller*, *Overblik* (vis som Risikomanager) |
| Når noget svigter | Se, hvad der er knyttet til kontrollen eller leverandøren: risici, services og kunder. Det siger, hvor I skal kigge, ikke hvad årsagen er. | *Afhængigheder* |
| Hvert kvartal | Accepter, der er udløbet, eller hvor tabet er steget siden. En kundes accept er ikke jeres egen, og omvendt. | *Risikoaccepter* |
| Hvert kvartal | Dækningen: nye huller efter nye trusler eller udfasede kontroller. | *Trusler* |
| Hvert kvartal | Hvilke sikkerhedsinvesteringer fjerner mest tab per krone. | *Beslutninger* |
| Hvert år | Genvurdér estimaterne, luk perioden, send ledelsesrapporten. | *Risici*, *Rapporter* |

## 4. Hvad ledelsen skal vide

Ledelsen har ikke brug for kontrolnumre eller teknik-id'er. Den har brug for:

- **Hvad cyber koster os**: det forventede tab om året og det dårlige år (ét ud
  af ti), på *Overblik* (vis som Ledelse).
- **Om vi er inden for appetitten**: fx "IT-tab over 2 mio. kr. højst én gang
  på 50 år" på *Appetit*.
- **Hvad vi skal gøre nu**: *Beslutninger* rangordner de planlagte kontroller
  efter det tab, de fjerner, målt mod hvad de koster. *Planlæg inden for
  budget* vælger det bedste sæt til et budget.
- **Hvor meget man kan stole på tallene**: modelkortet. Det siger, hvad
  estimaterne hviler på, og om de er tjekket mod det, der skete (*Tjek af
  prognoser*).

*Rapporter > Ledelsesrapport…* samler det hele i et Word-dokument eller en
PowerPoint-præsentation, på dansk eller engelsk.

## 5. Gode vaner

- **Ét scenarie, én risiko.** "Ransomware" og "databrud" er to risici, hvis
  de sker hver for sig. Lav ikke én risiko, der hedder "cyber".
- **Skriv hvorfor.** Skriv grunden til et estimat i dets begrundelse og
  grunden til en ændring i revisionsloggen. Næste år bliver du spurgt.
- **Lad data rette dig.** Registrér de incidents og tab, der faktisk sker.
  *Tjek af prognoser* sammenligner et lukket års prognose med det, der skete.
- **Få, gode KRI'er.** Brug fire eller fem, som I faktisk måler hver måned,
  ikke tyve, som ingen opdaterer.
- **Hullerne er et spørgsmål, ikke et svar.** En teknik eller en risiko uden
  kontrol kan være accepteret. Registrér hvem, hvorfor og hvor længe på
  *Risikoaccepter*.

## Læs videre

- [QUICK_GUIDE.da.md](QUICK_GUIDE.da.md): skrivebordsprogrammet på ti minutter
- [THREATS.md](THREATS.md): trusler, svagheder og ATT&CK-dækningen i detaljer (engelsk)
- [MODEL.md](MODEL.md): hvordan tallene beregnes (engelsk)
- [ROLE_DASHBOARD.md](ROLE_DASHBOARD.md): overblikket per rolle (engelsk)
