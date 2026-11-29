"""Message ratings, isolated from the points ledger."""
import sqlite3

class Ratings:
    def __init__(self, store):
        self.store = store
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS message_ratings(
                guild TEXT NOT NULL, channel TEXT NOT NULL, message TEXT NOT NULL,
                voter TEXT NOT NULL, stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5),
                PRIMARY KEY(guild,channel,message,voter))""")

    def change(self, guild, channel, message, voter, stars):
        if type(stars) is not int or not 0 <= stars <= 5:
            raise ValueError("별점 범위 오류")
        key = tuple(map(str,(guild,channel,message,voter)))
        with self.store.tx() as c:
            if stars:
                c.execute("""INSERT INTO message_ratings VALUES(?,?,?,?,?)
                    ON CONFLICT(guild,channel,message,voter) DO UPDATE SET stars=excluded.stars""", key+(stars,))
            else:
                c.execute("DELETE FROM message_ratings WHERE guild=? AND channel=? AND message=? AND voter=?",key)
            return self._summary(c,key)

    def summary(self,guild,channel,message,voter):
        with self.store.tx() as c:
            return self._summary(c,tuple(map(str,(guild,channel,message,voter))))

    @staticmethod
    def _summary(c,key):
        n,avg=c.execute("SELECT COUNT(*),AVG(stars) FROM message_ratings WHERE guild=? AND channel=? AND message=?",key[:3]).fetchone()
        mine=c.execute("SELECT stars FROM message_ratings WHERE guild=? AND channel=? AND message=? AND voter=?",key).fetchone()
        return n,avg,mine[0] if mine else 0
