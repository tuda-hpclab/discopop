all: clean prog

prog: main.o step.o random.o
	$(CXX) -o prog main.o step.o random.o $(CXXFLAGS)

main.o:
	$(CXX) -c -o main.o main.cpp $(CXXFLAGS)

step.o:
	$(CXX) -c -o step.o step.cpp $(CXXFLAGS)

random.o:
	$(CXX) -c -o random.o random.cpp $(CXXFLAGS)

clean:
	rm -rf .discopop
	rm -rf src/.discopop
	find . -not -name '*.cpp' -not -name Makefile -not -path '**/FileMapping.txt' -delete

veryclean: clean
	rm -f FileMapping.txt
