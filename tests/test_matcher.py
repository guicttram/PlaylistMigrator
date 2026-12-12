from cli_migrator.matching import Track, score_song, title_similarity
from cli_migrator.providers.ytmusic_search import find_match, score_video, to_candidate as cand

T = Track("Blinding Lights", ["The Weeknd"], "After Hours", 200_040)


def song(title="Blinding Lights", artist="The Weeknd", secs=200, vid="s1"):
    return {"videoId": vid, "title": title, "artists": [{"name": artist}], "duration_seconds": secs}


def video(title, channel="The Weeknd", secs=200, vid="v1"):
    return {"videoId": vid, "title": title, "artists": [{"name": channel}], "duration_seconds": secs}


class Fake:
    def __init__(self, songs=(), videos=(), albums=(), album_tracks=()):
        self.songs, self.videos, self.albums = list(songs), list(videos), list(albums)
        self.album_tracks, self.calls = list(album_tracks), []

    def search(self, query, filter, limit=10):
        self.calls.append(filter)
        return {"songs": self.songs, "videos": self.videos, "albums": self.albums}[filter]

    def get_album(self, browse_id):
        self.calls.append("get_album")
        return {"tracks": self.album_tracks}


def test_spotify_title_suffix_after_dash_is_ignored():
    t = Track('Promete - Ao Vivo', ["Luan Santana"], "Quando Chega a Noite (Ao Vivo)", 200_000)
    assert score_song(t, cand(song("Promete (Ao Vivo)", "Luan Santana", 200))) is not None
    t2 = Track('Holding Out for a Hero - From "Footloose" Soundtrack', ["Bonnie Tyler"], None, 250_000)
    assert score_song(t2, cand(song("Holding Out for a Hero", "Bonnie Tyler", 250))) is not None


def test_query_uses_plain_words_without_special_characters():
    t = Track('Wouldn\'t Change a Thing - From "Camp Rock 2: The Final Jam"', ["Demi Lovato"], None, 200_000)
    assert t.query == "Demi Lovato wouldnt change a thing from camp rock 2 the final jam"
    assert t.title_words == "wouldnt change a thing from camp rock 2 the final jam"


def test_title_similarity_ignores_punctuation_accents_and_case():
    assert title_similarity("Cê Topa!", "CE  TOPA") == 1.0
    assert title_similarity("Don't Stop Believin'", "Dont Stop Believin") == 1.0
    assert title_similarity("Promete - Ao Vivo", "Promete (Ao Vivo)") == 1.0
    assert title_similarity("Love", "Love Story") < 0.75


def test_second_songs_query_uses_only_the_name_words():
    class Q(Fake):
        def search(self, query, filter, limit=10):
            self.calls.append((filter, query))
            if filter == "songs" and query == "blinding lights":
                return [song()]
            return []
    yt = Q()
    assert find_match(yt, T).track_id == "s1"
    assert yt.calls == [("songs", "The Weeknd blinding lights"), ("songs", "blinding lights")]


def test_raw_spotify_text_is_the_last_query_variant():
    t = Track("Don't Stop - Remix", ["Journey"], None, 200_000)
    assert t.queries == ["Journey dont stop remix", "dont stop remix", "Journey Don't Stop - Remix"]
    assert Track("Plain", ["A"], None, 1).queries == ["A plain", "plain", "A Plain"]


def test_song_match_and_duration_tolerance():
    assert score_song(T, cand(song(secs=203))) is not None
    assert score_song(T, cand(song(secs=210))) is None


def test_song_rejects_other_artist():
    assert score_song(T, cand(song(artist="Someone Else"))) is None


def test_videos_not_searched_when_song_found():
    yt = Fake(songs=[song()], videos=[video("Blinding Lights (Official Audio)")])
    m = find_match(yt, T, audio_only_from_video=True)
    assert m.kind == "SONG" and yt.calls == ["songs"]


ALBUM = {"browseId": "MPREb_x", "title": "After Hours", "artists": [{"name": "The Weeknd"}]}


def test_album_lookup_finds_track_missing_from_song_search():
    # album tracks may come without an artists list: album artists are used instead
    yt = Fake(albums=[ALBUM], album_tracks=[{"videoId": "a1", "title": "Blinding Lights", "duration_seconds": 200}])
    m = find_match(yt, T)
    assert m.track_id == "a1" and m.kind == "SONG"
    assert yt.calls == ["songs", "songs", "songs", "albums", "get_album"]


def test_album_lookup_skips_wrong_album_and_runs_before_video_fallback():
    other = {**ALBUM, "title": "Starboy"}
    yt = Fake(albums=[other], videos=[video("The Weeknd - Blinding Lights (Official Audio)")])
    m = find_match(yt, T, audio_only_from_video=True)
    assert m.kind == "VIDEO_AUDIO" and yt.calls == ["songs", "songs", "songs", "albums", "videos"]


def test_album_lookup_needs_album_name():
    yt = Fake()
    assert find_match(yt, Track("Blinding Lights", ["The Weeknd"], None, 200_000)) is None
    assert yt.calls == ["songs", "songs", "songs"]  # three query variants; no album step


def test_fallback_disabled_by_default():
    yt = Fake(videos=[video("The Weeknd - Blinding Lights (Official Audio)")])
    assert find_match(yt, T) is None and "videos" not in yt.calls


def test_fallback_video_audio():
    yt = Fake(videos=[video("The Weeknd - Blinding Lights (Official Audio)", secs=205)])
    m = find_match(yt, T, audio_only_from_video=True)
    assert m and m.kind == "VIDEO_AUDIO"


def test_video_rejections():
    assert score_video(T, cand(video("Blinding Lights Live at Coachella"))) is None
    assert score_video(T, cand(video("Blinding Lights 1 hour loop", secs=3600))) is None
    assert score_video(T, cand(video("Blinding Lights", secs=230))) is None  # >15s
    assert score_video(T, cand(video("Blinding Lights", channel="Random Guy"))) is None


def test_bad_term_allowed_if_in_original_title():
    t = Track("Live and Let Die", ["Paul McCartney"], None, 191_000)
    assert score_video(t, cand(video("Live and Let Die", "Paul McCartney", 191))) is not None
