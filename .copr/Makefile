.PHONY: srpm
srpm:
	dnf -y install rpm-build cpio python3 gnupg2
	python3 packaging/sources.py srpm --outdir "$(outdir)"
