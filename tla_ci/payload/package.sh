cd "$out"
tar -czf cases.tgz cases
sha256sum *.whl cases.tgz compiler.sha > SHA256SUMS
cat SHA256SUMS
echo "@@ digest $(sha256sum SHA256SUMS | cut -d' ' -f1)"
