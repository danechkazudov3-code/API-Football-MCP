from tools.football_data_provider import DIVISIONS, parse_football_data_csv


SAMPLE = """Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,FTR,BbAvH,BbAvD,BbAvA
SP1,01/07/26,Ath Madrid,Barcelona,1,2,A,2.10,3.40,3.20
SP1,08/07/26,Barcelona,Ath Madrid,2,0,H,1.70,3.80,4.60
SP1,15/07/26,Real Madrid,Sevilla,,,,1.40,4.50,7.00
"""


def test_parse_football_data_csv_normalizes_finished_fixtures_and_odds():
    fixtures = parse_football_data_csv(
        SAMPLE, league_id=140, from_date="2026-07-01", to_date="2026-07-31"
    )
    assert len(fixtures) == 2
    first = fixtures[0]
    assert first["fixture"]["status"]["short"] == "FT"
    assert first["teams"]["home"]["name"] == "Ath Madrid"
    assert first["teams"]["away"]["name"] == "Barcelona"
    assert first["goals"] == {"home": 1, "away": 2}
    assert first["historical_odds"]["home"] == 2.10
    assert first["historical_odds"]["draw"] == 3.40
    assert first["historical_odds"]["away"] == 3.20
    assert fixtures[0]["teams"]["home"]["id"] == fixtures[1]["teams"]["away"]["id"]


def test_parse_football_data_csv_filters_dates_and_unfinished_rows():
    fixtures = parse_football_data_csv(
        SAMPLE, league_id=140, from_date="2026-07-01", to_date="2026-07-10"
    )
    assert len(fixtures) == 2
    assert all(item["goals"]["home"] is not None for item in fixtures)


def test_parse_football_data_csv_rejects_wrong_schema():
    import pytest
    with pytest.raises(ValueError, match="schema mismatch"):
        parse_football_data_csv(
            "Date,HomeTeam\n01/07/26,Ath Madrid\n",
            league_id=140, from_date="2026-07-01", to_date="2026-07-31"
        )


def test_parse_football_data_csv_accepts_four_digit_and_iso_dates():
    sample = """Date,HomeTeam,AwayTeam,FTHG,FTAG,BbAvH,BbAvD,BbAvA
01/08/2026,Ath Madrid,Barcelona,1,2,2.1,3.4,3.2
2026-08-08,Barcelona,Ath Madrid,2,0,1.7,3.8,4.6
"""
    fixtures = parse_football_data_csv(
        sample, league_id=140, from_date="2026-08-01", to_date="2026-08-31"
    )
    assert len(fixtures) == 2


def test_closing_avg_odds_are_preferred_and_source_columns_are_recorded():
    sample = """Date,HomeTeam,AwayTeam,FTHG,FTAG,AvgCH,AvgCD,AvgCA,B365CH,B365CD,B365CA,AvgH,AvgD,AvgA
01/08/2026,Ath Madrid,Barcelona,1,2,2.20,3.30,3.10,2.25,3.35,3.15,2.10,3.40,3.20
"""
    fixture = parse_football_data_csv(
        sample, league_id=140, from_date="2026-08-01", to_date="2026-08-31"
    )[0]
    odds = fixture["historical_odds"]
    assert odds["source"] == "Football-Data.co.uk avg_closing odds"
    assert odds["odds_timing"] == "closing"
    assert odds["source_columns"] == {
        "home": "AvgCH", "draw": "AvgCD", "away": "AvgCA"
    }
    assert (odds["home"], odds["draw"], odds["away"]) == (2.20, 3.30, 3.10)


def test_odds_fall_back_to_next_complete_market_without_mixing_columns():
    sample = """Date,HomeTeam,AwayTeam,FTHG,FTAG,AvgCH,AvgCD,AvgCA,B365CH,B365CD,B365CA,AvgH,AvgD,AvgA
01/08/2026,Ath Madrid,Barcelona,1,2,2.20,,3.10,2.25,3.35,3.15,2.10,3.40,3.20
"""
    fixture = parse_football_data_csv(
        sample, league_id=140, from_date="2026-08-01", to_date="2026-08-31"
    )[0]
    odds = fixture["historical_odds"]
    assert odds["source"] == "Football-Data.co.uk bet365_closing odds"
    assert odds["odds_timing"] == "closing"
    assert (odds["home"], odds["draw"], odds["away"]) == (2.25, 3.35, 3.15)



def test_historical_provider_maps_all_five_top_leagues():
    assert DIVISIONS == {
        39: "E0",
        140: "SP1",
        135: "I1",
        78: "D1",
        61: "F1",
    }



def test_parse_football_data_csv_uses_correct_league_name_for_each_division():
    expected = {
        39: "Premier League",
        140: "La Liga",
        135: "Serie A",
        78: "Bundesliga",
        61: "Ligue 1",
    }
    sample = """Date,HomeTeam,AwayTeam,FTHG,FTAG
01/08/2026,Team A,Team B,1,0
"""
    for league_id, league_name in expected.items():
        fixture = parse_football_data_csv(
            sample, league_id=league_id,
            from_date="2026-08-01", to_date="2026-08-31"
        )[0]
        assert fixture["league"]["name"] == league_name



def test_total_odds_prefer_complete_average_closing_pair():
    sample = """Date,HomeTeam,AwayTeam,FTHG,FTAG,AvgC>2.5,AvgC<2.5,B365C>2.5,B365C<2.5,Avg>2.5,Avg<2.5
01/08/2026,Team A,Team B,2,1,1.90,1.95,1.92,1.93,1.85,2.00
"""
    fixture = parse_football_data_csv(
        sample, league_id=39, from_date="2026-08-01", to_date="2026-08-31"
    )[0]
    totals = fixture["historical_odds"]["totals_2_5"]

    assert totals["source"] == "Football-Data.co.uk avg_closing total-goals odds"
    assert totals["odds_timing"] == "closing"
    assert totals["source_columns"] == {
        "over": "AvgC>2.5", "under": "AvgC<2.5"
    }
    assert (totals["over"], totals["under"]) == (1.90, 1.95)


def test_total_odds_fall_back_to_complete_bet365_closing_pair_without_mixing():
    sample = """Date,HomeTeam,AwayTeam,FTHG,FTAG,AvgC>2.5,AvgC<2.5,B365C>2.5,B365C<2.5,Avg>2.5,Avg<2.5
01/08/2026,Team A,Team B,2,1,1.90,,1.92,1.93,1.85,2.00
"""
    fixture = parse_football_data_csv(
        sample, league_id=39, from_date="2026-08-01", to_date="2026-08-31"
    )[0]
    totals = fixture["historical_odds"]["totals_2_5"]

    assert totals["source"] == "Football-Data.co.uk bet365_closing total-goals odds"
    assert totals["odds_timing"] == "closing"
    assert (totals["over"], totals["under"]) == (1.92, 1.93)


def test_total_odds_are_omitted_when_no_complete_same_source_pair_exists():
    sample = """Date,HomeTeam,AwayTeam,FTHG,FTAG,AvgC>2.5,AvgC<2.5,B365C>2.5,B365C<2.5,Avg>2.5,Avg<2.5
01/08/2026,Team A,Team B,2,1,1.90,,1.92,,1.85,2.00
"""
    fixture = parse_football_data_csv(
        sample, league_id=39, from_date="2026-08-01", to_date="2026-08-31"
    )[0]

    assert "totals_2_5" not in fixture["historical_odds"]
