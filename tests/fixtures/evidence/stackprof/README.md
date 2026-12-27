# StackProf profiles of Cart

Captured with Ruby 4.0.10 (arm64-darwin) and stackprof 0.2.28. The files are
unmodified JSON.generate output. The original checkout root for conversion is
`/private/tmp/repowise-6877-app`, with the indexed file at `lib/cart.rb`.
The driver runs via `-e` so it has no source file in the measured checkout.

From the repository root with the rbspy fixture from [PR #6384](https://github.com/repowise-dev/repowise/pull/6384)
(reproduced at `e40ac2643`) available,
copy the source into a fresh capture directory. Run the following in a shell
with the gem installed.

```sh
mkdir -p /private/tmp/repowise-6877-app/lib
cp tests/fixtures/evidence/rbspy/cart.rb /private/tmp/repowise-6877-app/lib/
cd /private/tmp/repowise-6877-app
ruby -e 'require "stackprof"
require "json"
[:cpu,:wall].each do |mode|
  result = StackProf.run(mode: mode, raw: true, interval: 1000) do
    load "/private/tmp/repowise-6877-app/lib/cart.rb"
    10000.times do
      cart = Cart.empty
      50.times { |i| cart.add(i) }
      3.times { cart.total }
    end
  end
  File.write("cart.#{mode}.stackprof.json", JSON.generate(result))
end'
```

Sampling varies between runs. Before replacing either fixture, inspect its
raw stacks and update the counts in the tests. In these captures, each sample
represents 1000 microseconds. The 42 CPU samples include 22 in Cart#add,
9 in Cart#total and 4 in Cart.empty (3 of those in Cart#initialize).
The 82 wall samples include 12 in Cart#add and 44 in Cart#total.

Both files contain 12 distinct frames outside the checkout. The raw leaf
counts for Cart#total are 1 CPU and 18 wall. Repowise charges Array#sum to
its innermost maintained caller, so Cart#total has 9 CPU and 44 wall self
samples in the database. Cart.empty keeps only its own self sample.

Use the sum of raw run counts when checking a new capture. StackProf 0.2.28
increments the summary counter even for an empty stack, which has no raw run.
