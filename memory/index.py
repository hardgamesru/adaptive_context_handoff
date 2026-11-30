from collections import Counter
import math
import re
import unicodedata


def tokens(text):
    text = unicodedata.normalize('NFKC', text)
    # No CamelCase split: this choice is fixed in v0.1.
    return tuple(t for t in re.split(r'[_\W]+', text.casefold(), flags=re.UNICODE) if t)


class Index:
    def __init__(self, records, k1=1.2, b=0.75):
        if not k1 > 0 or not 0 <= b <= 1:
            raise ValueError('Invalid BM25 parameters')
        self.documents = tuple(Counter(tokens(r.content)) for r in records)
        self.lengths = tuple(sum(d.values()) for d in self.documents)
        self.average = sum(self.lengths) / len(records) if records else 0
        self.df = Counter(t for d in self.documents for t in d)
        self.k1, self.b = k1, b

    def score(self, index, query):
        if not self.average:
            return 0.0
        doc = self.documents[index]
        n = len(self.documents)
        return sum(math.log(1 + (n - self.df[t] + .5) / (self.df[t] + .5)) *
            (doc[t] * (self.k1 + 1)) / (doc[t] + self.k1 * (1 - self.b + self.b * self.lengths[index] / self.average))
            for t in set(tokens(query)) if doc[t])
