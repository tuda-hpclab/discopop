all: clean prog

prog: main.o random.o
	$(CXX) -o prog main.o random.o $(CXXFLAGS)

main.o:
	$(CXX) -c -o main.o main.cpp $(CXXFLAGS)

random.o:
	$(CXX) -c -o random.o random.cpp $(CXXFLAGS)

clean:
	rm -rf .discopop
	rm -rf src/.discopop
	find . -not -name '*.cpp' -not -name Makefile -not -path '**/FileMapping.txt' -delete

veryclean: clean
	rm -f FileMapping.txt
